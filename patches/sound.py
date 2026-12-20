# MC2 sound patch for HyperHLE: deeper OpenAL buffer queue.
import os, re
n = int(os.environ.get("BUFFERS", "4"))
assert 2 <= n <= 12, "buffers muss zwischen 2 und 12 liegen"
p = "src/frameworks/audio_toolbox/audio_unit.rs"
s = open(p).read()
old = "    let remaining_buffers = queued_buffers.saturating_sub(processed_buffers);\n    if remaining_buffers > 1 {"
assert s.count(old) == 1, "Stelle im Audio-Code nicht gefunden"
s = s.replace(old,
    "    let remaining_buffers = queued_buffers.saturating_sub(processed_buffers);\n"
    f"    const TARGET_QUEUED_BUFFERS: i32 = {n};\n"
    "    if remaining_buffers >= TARGET_QUEUED_BUFFERS {")
start = "    let target_frames = (sample_rate\n"
end = "    env.mem.free(audio_buffer_list.cast_void());\n"
i = s.index(start); j = s.index(end, i) + len(end)
body = "\n".join(("    " + l if l.strip() else l) for l in s[i:j].split("\n")).rstrip()
dl = "context.DeleteBuffers(al_buffers.len() as i32, al_buffers.as_ptr());"
assert body.count(dl) == 1
body = body.replace(dl, dl + " al_buffers.clear();")
s = (s[:i]
     + "    let renders_needed = (TARGET_QUEUED_BUFFERS - remaining_buffers).clamp(1, 3);\n"
     + "    for _ in 0..renders_needed {\n" + body + "\n    }\n"
     + s[j:])
open(p, "w").write(s)
print("Patch ok, Puffer =", n)
