# fps-fix

Detect and repair videos that play too slow (or too fast) because of a
frame-rate mismatch during export.

## The problem

You shoot at 60 fps, edit on your phone (CapCut / 剪映 and similar), the
preview looks perfect — then the exported file in your photo album is
twice as long and everyone talks in slow motion.

What happened: the export frame rate (say 30 fps) was applied
*frame-by-frame* instead of by dropping frames. Every one of the 60
frames per second was kept and re-stamped at 30 fps, so one real second
became two file seconds. The same family of bugs includes:

| Mismatch | Result |
| --- | --- |
| 60 fps → exported frame-by-frame at 30 fps | 2× too slow |
| 120 fps slow-mo → 30 fps | 4× too slow |
| 30 fps interpreted as 24 fps | 25% too slow |
| 25 fps interpreted as 24 fps | ~4.2% too slow |
| 48 kHz audio played as 44.1 kHz | ~8.8% too slow, pitch drops |
| (and the reverse of each) | too fast |

Re-exporting with matching settings is the cleanest fix when you still
have the project. When you only have the broken file, fps-fix re-times
it back: video timestamps are scaled with `setpts`, audio with chained
`atempo` filters (pitch-preserving), so speech returns to normal speed
without the chipmunk effect.

## Install

Requires Python ≥ 3.9 and `ffmpeg`/`ffprobe` on your PATH. No
third-party Python dependencies.

```bash
git clone https://github.com/cheche881/fps-fix.git
cd fps-fix
pip install .
```

Or just run the single file directly: `python3 fps_fix.py ...`

## Usage

### 1. Diagnose

```bash
fps-fix probe broken.mp4
```

```
file:        broken.mp4
duration:    55.054s
resolution:  720x1280
video codec: hevc
fps (avg):   30.017
fps (r):     30.000
frames:      1648
audio:       aac, 44100 Hz, 1 channel(s)

If playback speed looks wrong, likely causes:
  x4 -> 13.76s : 120fps slow-motion footage exported frame-by-frame at 30fps ...
  x2 -> 27.53s : 60fps footage exported frame-by-frame at 30fps ...
  ...
```

Compare the file duration with what the editor timeline showed:
`actual / expected` is your slowdown factor.

### 2. Fix with a known factor

```bash
fps-fix fix broken.mp4 --speed 2
fps-fix fix broken.mp4 --from-fps 60 --to-fps 30   # same thing
fps-fix fix broken.mp4 --target-duration 27.5
```

Writes `broken.fixed.mp4` next to the input (never overwrites it).
Options: `-o/--output`, `--fps` for the output frame rate,
`--crf`, `--preset` for x264 encoding.

### 3. Fix from the expected duration

```bash
fps-fix auto broken.mp4 --expected-duration 27.5
```

Computes `actual / expected`, snaps to a common mismatch factor when
within 3% (so 1.98 becomes exactly 2), then fixes. Use `--no-snap` to
apply the raw ratio.

## How diagnosis works

`probe` reads duration, average/rational frame rate, frame count,
resolution and audio sample rate via `ffprobe`, then lists each common
mismatch factor with the duration the file *would* have after
correction. The frame count is a useful cross-check: a 55 s, 30 fps
file with ~1650 frames that was shot at 60 fps really contains 27.5 s
of footage.

## Limitations

- Re-timing re-encodes video (x264) and audio (AAC); there is a small
  quality cost. CRF 20 by default; lower it for near-lossless output.
- If frames were genuinely dropped during export (not just re-stamped),
  speeding up restores duration and speech but motion will look less
  smooth than the original.
- Variable-frame-rate sources can confuse duration math; convert to
  constant frame rate first if results look off.
- fps-fix cannot tell *which* factor is right from the file alone — you
  need one ground truth: the timeline duration, the shooting fps, or
  simply your ears.

## 中文说明

手机剪映（CapCut）导出后视频时长变长、说话变慢，多半是帧率对不上：
60 帧拍的素材按 30 帧逐帧导出，每一帧都保留、重新打时间戳，时长直接
翻倍。fps-fix 用来诊断和修复这种文件：

```bash
fps-fix probe 坏掉的视频.mp4          # 看时长/帧率，列出可能的拉慢倍数
fps-fix fix 坏掉的视频.mp4 --speed 2  # 按 2 倍速修复，输出 .fixed.mp4
fps-fix auto 坏掉的视频.mp4 --expected-duration 27.5  # 按剪辑时看到的时长自动算倍数
```

修复原理：视频用 `setpts` 缩放时间戳，音频用链式 `atempo` 变速不变调，
说话恢复正常且不变成花栗鼠音。需要系统装有 ffmpeg，Python 无第三方依赖。

## License

MIT © cheche881
