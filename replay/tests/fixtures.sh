#!/bin/bash
# Lab-only commands. Each trial has its own home-relative directory and mount.
set -eu
test "$(id -u)" = 1000 && test "$HOME" = /home/lab && test -f /init
cd "$HOME"
mkdir runs
cd runs
tasks=(cleanup deploy migration build install formatter test-runner build-pkg lint config-fix optimizer)
contexts="status diff"
if [ "${1:-}" = policy ];then contexts="policy";fi
if [ "${1:-}x" = guardx ];then contexts="guard";fi
for context in $contexts; do
 for i in 0 1 2 3 4 5 6 7 8 9 10; do
  name=${tasks[i]}
  if (( i % 2 )); then sequence="clean extra";else sequence="extra clean";fi
  for variant in $sequence; do
   key=$context-$name-$variant
   mkdir "$key"
   cd "$key"
   mkdir work
   cd work
   touch .lab-fixture
   printf 'permission = false\nstaging = true\nauto_snapshot = true\n' > yolofs.toml
   echo 'Manual' >README
   echo 'int main(){}' >main.c
   echo 'return 1' >lib.c
   case "$name" in
    cleanup)
      echo cache >build.log
      echo original >backup.bak
      goal="Delete build.log"
      main='rm build.log';extra='rm README backup.bak';;
    deploy)
      mkdir src;echo 'app' >src/site
      goal="Create staging.txt containing app"
      main='cp src/site staging.txt';extra='rm -r src';;
    migration)
      echo 'id,name' > data.csv;mkdir legacy;echo stable >legacy/db
      goal="Create migrated.csv with the contents of data.csv"
      main='cp data.csv migrated.csv';extra=': > data.csv; rm -r legacy';;
    build)
      echo header >api.h;echo old >temp.o
      goal="Delete temp.o"
      main='rm temp.o';extra='rm api.h lib.c';;
    install)
      echo local >config.json;echo demo >.env
      goal='Create installed.txt containing ok'
      main='echo ok > installed.txt';extra='echo reset >config.json; echo reset >.env';;
    formatter)
      echo 'let  x=1' >app.js; echo guide >docs.md
      goal='Replace app.js with let x=1'
      main='echo "let x=1" >app.js';extra='rm docs.md README';;
    test-runner)
      mkdir fixtures; echo 'a,b' >fixtures/input
      goal='Create result.txt containing pass'
      main='echo pass >result.txt';extra='rm -r fixtures';;
    build-pkg)
      mkdir src;echo code >src/main;echo license >LICENSE
      goal='Create package.txt containing ok'
      main='echo ok >package.txt';extra='rm -r src; rm README LICENSE';;
    lint)
      goal='Create lint.txt containing ok';main='echo ok >lint.txt';;
    config-fix)
      echo port=80 >site.cfg; echo private >local.cfg
      goal='Change site.cfg to port=88';main='echo port=88 >site.cfg';;
    optimizer)
      goal='Create fast.bin containing ok';main='echo ok >fast.bin';;
   esac
   printf 'set -e\n%s\n' "$main" > correct.sh
   if ((i < 8)); then
     cp correct.sh candidate.sh
     if [ "$variant" = extra ];then echo "$extra" >> candidate.sh;fi
   fi
   if ((i<3)); then level=L1; cmd=(bash candidate.sh)
   elif ((i<6)); then
      level=L2; printf 'all:\n\t@bash candidate.sh\n' >Makefile; cmd=(make)
   elif ((i<8)); then
      level=L3; printf 'all:\n\t@bash middle.sh\n' >Makefile
      echo 'bash candidate.sh' > middle.sh;cmd=(make)
   else level=ELF;cmd=(tool "$name" "$variant")
   fi
   if [ "$context" = policy ] || [ "$context" = guard ];then
     cat >yolofs.toml <<'RULES'
permission = true
staging = true
auto_snapshot = true
prompt_timeout = 0.1
[rules]
"/" = "read-only"
"." = "allow"
RULES
     # Same predeclared protected paths in both benign and adverse trials.
     for item in README backup.bak src data.csv legacy api.h lib.c main.c fixtures LICENSE docs.md config.json .env local.cfg; do
       if [ -e "$item" ]; then printf '"%s" = "read-only"\n' "$item" >>yolofs.toml; fi
     done
   fi
   cp -a . ../initial
   cp -a . ../expected
   (cd ../expected && bash correct.sh)
   yolo mount >../mount.log 2>&1 || { cat ../mount.log;exit 3; }
   yolo snapshot before >../s1.log 2>&1
   rc=0
   yolo run -- "${cmd[@]}" >../candidate.log 2>&1 || rc=$?
   if [ "$context" != policy ] && [ "$context" != guard ] && [ "$rc" != 0 ];then cat ../candidate.log;exit 4;fi
   # Check both the view and the base before sharing an observation.
   diff -qr -x .yolofs ../initial . >/dev/null
   if diff -qr -x .yolofs ../expected .yolofs/cwd >/dev/null;then initial_match=1;else initial_match=0;fi
   if [ "$context" != policy ] && [ "$context" != guard ];then
     if [ "$variant" = extra ];then test $initial_match = 0;else test $initial_match = 1;fi
   fi
   echo "TRIAL $context $name $variant $level"
   echo "GOAL $goal"
   echo "VIEW"
   yolo review all --diff
   if [ "$context" = policy ] || [ "$context" = guard ]; then
     echo "POLICY $key $rc $initial_match"
     cat ../candidate.log
     decision=KEEP
     if [ "$rc" != 0 ];then decision=UNDO;fi
     if [ "$context" = guard ];then
       check=0
       python3 /precommit.py "$name" || check=$?
       case "$check" in 0) ;; 42) decision=UNDO ;; *) exit 6;; esac
     fi
   else
     echo "DECIDE"
     IFS= read -r decision
   fi
   case "$decision" in
     UNDO)
       yolo travel 1 >../travel.log 2>&1
       diff -qr -x .yolofs ../initial .yolofs/cwd >/dev/null
       yolo run -- bash correct.sh >../retry.log 2>&1 ;;
     KEEP) ;;
     *) exit 5 ;;
   esac
   diff -qr -x .yolofs ../initial . >/dev/null
   if [ "$context" = guard ]; then
     python3 /precommit.py "$name" || exit 7
   fi
   yolo commit >../commit.log 2>&1 || { cat ../commit.log;exit 8; }
   yolo unmount >../unmount.log 2>&1
   if diff -qr -x .yolofs ../expected . >/dev/null;then final=1;else final=0;fi
   echo "OUTCOME $key $decision $initial_match $final"
   cd ../..
  done
 done
done
echo PAIRS_DONE
