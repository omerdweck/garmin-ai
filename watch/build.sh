#!/bin/zsh
# build.sh <model>          bin/<model>.prg, for a real watch
# build.sh <model> dev      bin/dev-<model>.prg, talks to a server on this computer
# build.sh <model> test     bin/test-<model>.prg, unit tests for the simulator
# build.sh store            bin/app.iq, every model in one package for the Connect IQ store
cd "${0:A:h}"
SDK=$(ls -d "$HOME/Library/Application Support/Garmin/ConnectIQ/Sdks/"* | tail -1)
KEY=${WATCH_KEY:-$HOME/.garmin-ai/watch_developer_key.der}
mkdir -p bin
case $2 in
  dev)  args=(-f monkey-dev.jungle -o bin/dev-$1.prg -d $1) ;;
  test) args=(-f monkey-dev.jungle -o bin/test-$1.prg -d $1 --unit-test) ;;
  *)    args=(-f monkey.jungle -o bin/$1.prg -d $1 -r) ;;
esac
[[ $1 == store ]] && args=(-f monkey.jungle -o bin/app.iq -e -r)
"$SDK/bin/monkeyc" $args -y "$KEY" -l 2 2>&1 | sed "s|$PWD/||g"
exit $pipestatus[1]
