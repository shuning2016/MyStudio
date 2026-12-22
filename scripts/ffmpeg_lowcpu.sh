#!/bin/bash
# 限流的 ffmpeg（Shuning 2026-12-22：ffmpeg 默认占满所有核，出片和跑测试时把 Mac 拖慢）。
#   - 每个 ffmpeg 最多 FFMPEG_THREADS 个线程（默认 2；server.py 出片时设 4）
#   - nice 10：前台 App 优先，Mac 空闲时照样跑满这几个线程
# server.py 和 scripts/run_tests.sh 通过 FFMPEG_BIN 指过来；FFMPEG_REAL 是真正的 ffmpeg。
real="${FFMPEG_REAL:-$(command -v ffmpeg || echo "$HOME/.local/bin/ffmpeg")}"
t="${FFMPEG_THREADS:-2}"
n=$#
if [ "$n" -ge 2 ] && [ "${!n}" != "-" ] && [ "${@:n-1:1}" = "-i" ]; then exec nice -n 10 "$real" "$@"; fi   # 只读一个文件、没有输出：不用加
exec nice -n 10 "$real" -filter_threads 1 -filter_complex_threads 1 "${@:1:n-1}" -threads "$t" "${!n}"   # 线程数放在最后一个参数（输出文件）前面，才管得到编码
