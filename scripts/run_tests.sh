#!/bin/bash
# 跑全部测试，不把 Mac 占满（Shuning 2026-12-22：测试开的 ffmpeg 占了很多 CPU）。
#   - 整个测试放到后台优先级（taskpolicy -b + nice），前台 App 和正式出片优先
#   - 每个 ffmpeg 最多 2 个线程；同时最多跑 2 套（浏览器的 5 套单独按顺序跑）
#   - Ctrl-C 或中途被停：把开出来的测试和 ffmpeg 一起停掉，不留在后台
#     （测试放在后台跑、这里 wait：前台管道会让 trap 等到全部跑完才执行，xargs 就成了孤儿继续开测试）
# 用法：bash scripts/run_tests.sh            全部
#      bash scripts/run_tests.sh chain sound  只跑名字里带这些词的
cd "$(dirname "$0")/.."
# 优先 ~/.local/bin/ffmpeg（ffmpeg-full，带 libass）：Homebrew 的 ffmpeg 9.x 没有 ass 滤镜，烧字幕的 10 套测试会挂（2027-01-01）
export FFMPEG_REAL="${FFMPEG_REAL:-$([ -x "$HOME/.local/bin/ffmpeg" ] && echo "$HOME/.local/bin/ffmpeg" || command -v ffmpeg)}"
export FFMPEG_BIN="$PWD/scripts/ffmpeg_lowcpu.sh" FFMPEG_THREADS=2
P="${TEST_PARALLEL:-2}"; out="$(mktemp -d)"; me="$PWD"
stop() {
  pkill -f "xargs -P $P -I{} bash -c run" 2>/dev/null; pkill -f "bash -c run " 2>/dev/null
  pkill -f "$me/tests/.*_test.py" 2>/dev/null; pkill -f "python3 tests/.*_test.py" 2>/dev/null
  sleep 1; pkill -9 -f "python3 tests/.*_test.py" 2>/dev/null; rm -rf "$out"; exit 130
}
trap stop INT TERM HUP
all=$(ls tests/*_test.py | sed 's#tests/##; s#_test.py##')
[ $# -gt 0 ] && all=$(echo "$all" | grep -E "$(IFS='|'; echo "$*")")
ui=$(echo "$all" | grep -E '^(anime_ui|library_ui|ui_flow|sw_update|stop_ui)$'); rest=$(echo "$all" | grep -v -E '^(anime_ui|library_ui|ui_flow|sw_update|stop_ui)$')
run() { taskpolicy -b nice -n 15 python3 "tests/$1_test.py" > "$out/$1.log" 2>&1 && echo "✅ $1" || echo "❌ $1"; }
export -f run; export out
{ echo "$rest" | grep . | xargs -P "$P" -I{} bash -c 'run {}'; for f in $ui; do run "$f"; done; } > "$out/summary" &
wait $!; cat "$out/summary"
n=$(grep -c . "$out/summary"); bad=$(grep -c '^❌' "$out/summary")
for f in $(grep '^❌' "$out/summary" | sed 's/^❌ //'); do echo "---- $f"; grep -E '^(❌|✗)|Error|^\[stitch\]' "$out/$f.log" | head -8; done
echo "共 $n 套，失败 $bad"; rm -rf "$out"; [ "$bad" -eq 0 ]
