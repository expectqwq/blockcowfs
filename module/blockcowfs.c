// SPDX-License-Identifier: GPL-2.0
/* Linux 6.8, x86-64. Volatile lower filesystem for the YoloFS experiment. */
#include <linux/module.h>
#include <linux/pagemap.h>
#include <linux/uio.h>
#include <linux/slab.h>
#include <linux/fs.h>
#include <linux/refcount.h>
#include <linux/namei.h>
#include <linux/mount.h>
#include <linux/highmem.h>

#define FAN 256U
#define EXTENT ((loff_t)FAN * PAGE_SIZE)
#define LIMIT (FAN * EXTENT)
#define MAGIC 0x62636f77
static_assert(PAGE_SIZE == 4096);

enum policy { EAGER, LAZY, BLOCK };
struct stats {
	u64 live_pages, live_nodes, live_roots, new_pages, data_copied;
	u64 nodes_cloned, shared_ranges, deep_ranges, new_roots;
};
#define GET_STATS _IOR('B', 7, struct stats)

struct store {
	struct mutex lock; /* Protects the tree edges and counters on this mount. */
	enum policy mode;
	struct stats stats;
};
struct node {
	refcount_t refs; /* Number of root entries pointing here. */
	unsigned int mapped;
	struct page *page[FAN]; /* Each non-null entry owns one page reference. */
};
struct root {
	struct node *slot[FAN];
};

static struct node *new_node(struct store *s)
{
	struct node *n = kzalloc(sizeof(*n), GFP_NOFS);

	if (n) {
		refcount_set(&n->refs, 1);
		s->stats.live_nodes++;
	}
	return n;
}

static struct page *new_page(struct store *s, struct page *src, bool zero)
{
	struct page *p = alloc_page(GFP_NOFS | (zero ? __GFP_ZERO : 0));

	if (p) {
		if (src) {
			copy_highpage(p, src);
			s->stats.data_copied += PAGE_SIZE;
		}
		s->stats.new_pages++;
		s->stats.live_pages++;
	}
	return p;
}

static void drop_page(struct store *s, struct page *p)
{
	if (!p)
		return;
	if (page_count(p) == 1)
		s->stats.live_pages--;
	put_page(p);
}

static void drop_node(struct store *s, struct node *n)
{
	unsigned int i;

	if (!n || !refcount_dec_and_test(&n->refs))
		return;
	for (i = 0; i < FAN; i++)
		drop_page(s, n->page[i]);
	s->stats.live_nodes--;
	kfree(n);
}

/* A shallow path copy retains the 256 page pointers. A deep copy is the
 * control case. Build privately so partial failure cannot change old data. */
static struct node *dup_node(struct store *s, struct node *src, bool deep)
{
	struct node *n = new_node(s);
	unsigned int i;

	if (!n)
		return NULL;
	for (i = 0; i < FAN; i++) {
		struct page *p = src->page[i];

		if (!p)
			continue;
		if (deep) {
			p = new_page(s, p, false);
			if (!p) {
				drop_node(s, n);
				return NULL;
			}
		} else {
			get_page(p);
		}
		n->page[i] = p;
		n->mapped++;
	}
	s->stats.nodes_cloned++;
	return n;
}

/* LAZY never creates shallow copies. After a successful first write none
 * of the modified file's old data pages are shared with older versions. */
static int detach_file(struct store *s, struct root *r)
{
	unsigned int i;

	for (i = 0; i < FAN; i++) {
		struct node *old = r->slot[i], *copy;

		if (!old || refcount_read(&old->refs) == 1)
			continue;
		copy = dup_node(s, old, true);
		if (!copy)
			return -ENOMEM;
		r->slot[i] = copy;
		drop_node(s, old);
	}
	return 0;
}

static int private_node(struct store *s, struct node **slot)
{
	struct node *old = *slot, *n;

	if (old && refcount_read(&old->refs) == 1)
		return 0;
	n = old ? dup_node(s, old, s->mode != BLOCK) : new_node(s);
	if (!n)
		return -ENOMEM;
	*slot = n;
	drop_node(s, old);
	return 0;
}

/* Call after private_node. A shared subtree can own a page whose own
 * refcount is still one, so testing the page alone would corrupt snapshots. */
static int private_page(struct store *s, struct page **slot, bool keep)
{
	struct page *old = *slot, *p;

	if (old && page_count(old) == 1)
		return 0;
	p = new_page(s, keep ? old : NULL, keep && !old);
	if (!p)
		return -ENOMEM;
	*slot = p;
	drop_page(s, old);
	return 0;
}

static ssize_t bc_read(struct kiocb *io, struct iov_iter *to)
{
	struct inode *inode = file_inode(io->ki_filp);
	struct store *s = inode->i_sb->s_fs_info;
	struct root *r = inode->i_private;
	loff_t pos = io->ki_pos;
	ssize_t done = 0;
	void *buf;

	if (pos < 0)
		return -EINVAL;
	if (!iov_iter_count(to))
		return 0;
	buf = kmalloc(PAGE_SIZE, GFP_KERNEL);
	if (!buf)
		return -ENOMEM;

	while (iov_iter_count(to)) {
		struct node *n;
		struct page *p;
		size_t count, copied, off = offset_in_page(pos);
		loff_t size;

		mutex_lock(&s->lock);
		size = i_size_read(inode);
		if (pos >= size) {
			mutex_unlock(&s->lock);
			break;
		}
		count = min_t(loff_t, size - pos, PAGE_SIZE - off);
		count = min(count, iov_iter_count(to));
		n = r->slot[pos / EXTENT];
		p = n ? n->page[(pos >> PAGE_SHIFT) % FAN] : NULL;
		if (p)
			memcpy(buf, page_address(p) + off, count);
		else
			memset(buf, 0, count);
		mutex_unlock(&s->lock);

		copied = copy_to_iter(buf, count, to);
		done += copied;
		pos += copied;
		if (copied < count) {
			if (!done)
				done = -EFAULT;
			break;
		}
	}
	io->ki_pos = pos;
	kfree(buf);
	return done;
}

static ssize_t bc_write(struct kiocb *io, struct iov_iter *from)
{
	struct file *file = io->ki_filp;
	struct inode *inode = file_inode(file);
	struct store *s = inode->i_sb->s_fs_info;
	struct root *r = inode->i_private;
	ssize_t done = 0, ret;
	void *buf;

	if (!iov_iter_count(from))
		return 0;
	buf = kmalloc(PAGE_SIZE, GFP_KERNEL);
	if (!buf)
		return -ENOMEM;
	inode_lock(inode);
	ret = generic_write_checks(io, from);
	if (ret <= 0)
		goto out;
	ret = file_remove_privs(file);
	if (!ret)
		ret = file_update_time(file);
	if (ret)
		goto out;

	while (iov_iter_count(from)) {
		loff_t pos = io->ki_pos;
		size_t off = offset_in_page(pos);
		size_t want = min(iov_iter_count(from), PAGE_SIZE - off);
		size_t count = copy_from_iter(buf, want, from);
		struct node **slot;
		struct page **page;
		bool hole;

		if (!count) {
			ret = -EFAULT;
			break;
		}
		if (pos < 0 || pos >= LIMIT) {
			ret = -EFBIG;
			iov_iter_revert(from, count);
			break;
		}
		mutex_lock(&s->lock);
		if (s->mode == LAZY && !done) {
			ret = detach_file(s, r);
			if (ret)
				goto failed;
		}
		slot = &r->slot[pos / EXTENT];
		ret = private_node(s, slot);
		if (ret)
			goto failed;
		page = &(*slot)->page[(pos >> PAGE_SHIFT) % FAN];
		hole = !*page;
		ret = private_page(s, page, count != PAGE_SIZE);
		if (ret)
			goto failed;
		if (hole) {
			(*slot)->mapped++;
			inode->i_blocks += PAGE_SIZE / 512;
		}
		memcpy(page_address(*page) + off, buf, count);
		io->ki_pos += count;
		done += count;
		if (io->ki_pos > i_size_read(inode))
			i_size_write(inode, io->ki_pos);
		mutex_unlock(&s->lock);
		if (count < want)
			break;
		continue;
failed:
		mutex_unlock(&s->lock);
		iov_iter_revert(from, count);
		break;
	}
out:
	inode_unlock(inode);
	kfree(buf);
	return done ? done : ret;
}

/* Match YoloFS's sequential copy-up protocol. The last source subtree is
 * shareable even when short: all bytes beyond i_size are zero, and cloning
 * requires an empty destination suffix. */
static ssize_t bc_copy(struct file *in, loff_t from, struct file *out,
		       loff_t pos, size_t len, unsigned int flags)
{
	struct inode *src = file_inode(in), *dst = file_inode(out);
	struct store *s = dst->i_sb->s_fs_info;
	struct root *a = src->i_private, *b = dst->i_private;
	ssize_t ret;
	unsigned int idx;

	if (src->i_sb != dst->i_sb)
		return -EXDEV;
	if (src == dst || flags || from != pos || pos < 0 || pos >= LIMIT ||
	    pos % EXTENT || len > EXTENT)
		return -EOPNOTSUPP;
	if (!len)
		return 0;
	idx = pos / EXTENT;
	lock_two_nondirectories(src, dst);
	ret = -EOPNOTSUPP;
	if (pos != i_size_read(dst) || pos + len > i_size_read(src) ||
	    (len != EXTENT && pos + len != i_size_read(src)))
		goto out;

	ret = file_remove_privs(out);
	if (!ret)
		ret = file_update_time(out);
	if (ret)
		goto out;
	mutex_lock(&s->lock);
	if (b->slot[idx]) {
		ret = -EOPNOTSUPP;
		goto unlock;
	}
	if (a->slot[idx]) {
		struct node *n = a->slot[idx];

		if (s->mode == EAGER) {
			n = dup_node(s, n, true);
			if (!n) {
				ret = -ENOMEM;
				goto unlock;
			}
			s->stats.deep_ranges++;
		} else {
			refcount_inc(&n->refs);
			s->stats.shared_ranges++;
		}
		b->slot[idx] = n;
		dst->i_blocks += n->mapped * (PAGE_SIZE / 512);
	}
	i_size_write(dst, pos + len);
	ret = len;
unlock:
	mutex_unlock(&s->lock);
out:
	unlock_two_nondirectories(src, dst);
	return ret;
}

/* The source node may be shared. Do all fallible work before cutting any
 * edge or clearing the tail, then discard entire trailing subtrees. */
static int shrink(struct inode *inode, loff_t len)
{
	struct store *s = inode->i_sb->s_fs_info;
	struct root *r = inode->i_private;
	unsigned int i = len / EXTENT;
	unsigned int off = offset_in_page(len);
	unsigned int j = (len >> PAGE_SHIFT) % FAN;
	int err;

	if (len % EXTENT && r->slot[i]) {
		struct node *n;

		err = private_node(s, &r->slot[i]);
		if (err)
			return err;
		n = r->slot[i];
		if (off && n->page[j]) {
			err = private_page(s, &n->page[j], true);
			if (err)
				return err;
			memset(page_address(n->page[j]) + off, 0, PAGE_SIZE - off);
		}
		for (j += !!off; j < FAN; j++) {
			if (!n->page[j])
				continue;
			drop_page(s, n->page[j]);
			n->page[j] = NULL;
			inode->i_blocks -= PAGE_SIZE / 512;
			n->mapped--;
		}
		if (!n->mapped) {
			drop_node(s, n);
			r->slot[i] = NULL;
		}
	}
	for (i += !!(len % EXTENT); i < FAN; i++) {
		if (!r->slot[i])
			continue;
		inode->i_blocks -= r->slot[i]->mapped * (PAGE_SIZE / 512);
		drop_node(s, r->slot[i]);
		r->slot[i] = NULL;
	}
	return 0;
}

static int bc_setattr(struct mnt_idmap *idmap, struct dentry *d, struct iattr *attr)
{
	struct inode *inode = d_inode(d);
	struct store *s = inode->i_sb->s_fs_info;
	int ret = setattr_prepare(idmap, d, attr);

	if (ret)
		return ret;
	if (attr->ia_valid & ATTR_SIZE) {
		loff_t len = attr->ia_size;

		if (!S_ISREG(inode->i_mode) || len < 0 || len > LIMIT)
			return -EINVAL;
		mutex_lock(&s->lock);
		if (len < i_size_read(inode))
			ret = shrink(inode, len);
		if (!ret)
			i_size_write(inode, len);
		mutex_unlock(&s->lock);
		if (ret)
			return ret;
	}
	setattr_copy(idmap, inode, attr);
	return 0;
}

static long bc_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct store *s = file_inode(file)->i_sb->s_fs_info;
	struct stats snap;

	if (cmd != GET_STATS)
		return -ENOTTY;
	mutex_lock(&s->lock);
	snap = s->stats;
	mutex_unlock(&s->lock);
	return copy_to_user((void __user *)arg, &snap, sizeof(snap)) ? -EFAULT : 0;
}

static const struct file_operations regular_ops = {
	.owner = THIS_MODULE,
	.llseek = generic_file_llseek,
	.read_iter = bc_read,
	.write_iter = bc_write,
	.copy_file_range = bc_copy,
	.unlocked_ioctl = bc_ioctl,
	.fsync = noop_fsync,
};
static const struct inode_operations regular_inode_ops = {
	.setattr = bc_setattr,
};
static const struct inode_operations dir_inode_ops;

static struct inode *make_inode(struct super_block *sb, struct inode *dir,
				umode_t mode)
{
	struct store *s = sb->s_fs_info;
	struct inode *inode = new_inode(sb);

	if (!inode)
		return NULL;
	inode_init_owner(&nop_mnt_idmap, inode, dir, mode);
	inode->i_ino = get_next_ino();
	simple_inode_init_ts(inode);
	if (S_ISDIR(mode)) {
		inode->i_op = &dir_inode_ops;
		inode->i_fop = &simple_dir_operations;
		inc_nlink(inode);
	} else if (S_ISREG(mode)) {
		inode->i_private = kzalloc(sizeof(struct root), GFP_KERNEL);
		if (!inode->i_private) {
			iput(inode);
			return NULL;
		}
		mutex_lock(&s->lock);
		s->stats.live_roots++;
		s->stats.new_roots++;
		mutex_unlock(&s->lock);
		inode->i_op = &regular_inode_ops;
		inode->i_fop = &regular_ops;
	} else {
		inode->i_op = &simple_symlink_inode_operations;
	}
	return inode;
}

static int bc_add(struct inode *dir, struct dentry *d, umode_t mode, const char *link)
{
	struct inode *inode = make_inode(dir->i_sb, dir, mode);

	if (!inode)
		return -ENOMEM;
	if (link) {
		inode->i_link = kstrdup(link, GFP_KERNEL);
		if (!inode->i_link) {
			iput(inode);
			return -ENOMEM;
		}
		i_size_write(inode, strlen(link));
	}
	if (S_ISDIR(mode))
		inc_nlink(dir);
	d_instantiate(d, inode);
	dget(d); /* Pinned until simple_unlink / simple_rmdir or kill_litter_super. */
	inode_set_mtime_to_ts(dir, inode_set_ctime_current(dir));
	return 0;
}

static int bc_create(struct mnt_idmap *idmap, struct inode *dir, struct dentry *d,
		     umode_t mode, bool excl)
{
	return bc_add(dir, d, S_IFREG | mode, NULL);
}

static int bc_mkdir(struct mnt_idmap *idmap, struct inode *dir, struct dentry *d,
		    umode_t mode)
{
	return bc_add(dir, d, S_IFDIR | mode, NULL);
}

static int bc_symlink(struct mnt_idmap *idmap, struct inode *dir,
		      struct dentry *d, const char *link)
{
	return bc_add(dir, d, S_IFLNK | 0777, link);
}

static const struct inode_operations dir_inode_ops = {
	.lookup = simple_lookup,
	.mkdir = bc_mkdir,
	.rmdir = simple_rmdir,
	.create = bc_create,
	.unlink = simple_unlink,
	.symlink = bc_symlink,
	.rename = simple_rename,
	.setattr = bc_setattr,
};

static void bc_evict(struct inode *inode)
{
	struct store *s = inode->i_sb->s_fs_info;
	struct root *r = inode->i_private;
	unsigned int i;

	if (S_ISREG(inode->i_mode) && r) {
		mutex_lock(&s->lock);
		for (i = 0; i < FAN; i++)
			drop_node(s, r->slot[i]);
		s->stats.live_roots--;
		mutex_unlock(&s->lock);
		kfree(r);
	}
	if (S_ISLNK(inode->i_mode))
		kfree_rcu_mightsleep(inode->i_link);
	truncate_inode_pages_final(inode->i_mapping);
	clear_inode(inode);
}

static const struct super_operations super_ops = {
	.statfs = simple_statfs,
	.drop_inode = generic_delete_inode,
	.evict_inode = bc_evict,
};

static int bc_fill(struct super_block *sb, void *data, int silent)
{
	struct store *s;
	const char *mode = data ? data : "block";
	struct inode *inode;

	s = kzalloc(sizeof(*s), GFP_KERNEL);
	if (!s)
		return -ENOMEM;
	if (!strcmp(mode, "eager"))
		s->mode = EAGER;
	else if (!strcmp(mode, "lazy"))
		s->mode = LAZY;
	else if (!strcmp(mode, "block"))
		s->mode = BLOCK;
	else {
		kfree(s);
		return -EINVAL;
	}
	mutex_init(&s->lock);
	sb->s_fs_info = s;
	sb->s_magic = MAGIC;
	sb->s_maxbytes = LIMIT;
	sb->s_blocksize = PAGE_SIZE;
	sb->s_blocksize_bits = PAGE_SHIFT;
	sb->s_op = &super_ops;
	sb->s_time_gran = 1;
	inode = make_inode(sb, NULL, S_IFDIR | 0755);
	if (!inode)
		return -ENOMEM;
	sb->s_root = d_make_root(inode);
	return sb->s_root ? 0 : -ENOMEM;
}

static struct dentry *bc_mount(struct file_system_type *type, int flags,
			       const char *dev, void *data)
{
	return mount_nodev(type, flags, data, bc_fill);
}

static void bc_kill(struct super_block *sb)
{
	struct store *s = sb->s_fs_info;

	kill_litter_super(sb);
	if (s) {
		WARN_ON(s->stats.live_pages || s->stats.live_nodes || s->stats.live_roots);
		kfree(s);
	}
}

static struct file_system_type bc_type = {
	.owner = THIS_MODULE,
	.name = "blockcowfs",
	.mount = bc_mount,
	.kill_sb = bc_kill,
};
static int __init bc_init(void)
{
	return register_filesystem(&bc_type);
}
static void __exit bc_exit(void)
{
	unregister_filesystem(&bc_type);
}
module_init(bc_init);
module_exit(bc_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Block CoW lower filesystem for YoloFS experiments");
