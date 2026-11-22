# 一次性修复脚本：把 WidthEditDialog 里被真实换行截断的字符串字面量补回
# `\n` 转义（此前经 bash heredoc 的反斜杠被减半所致）。用完即删。
import io

p = 'src/app/views/dialogs/principle_dialogs.py'

# 清除调试标记
src = io.open(p, encoding='utf-8').read()
marker_line = "SECTION2_MARKER_TEST_12345\n"
assert marker_line in src
src = src.replace(marker_line, "", 1)

BS_N = chr(92) + chr(110)  # 反斜杠 + n 两个字符

lines = src.splitlines(keepends=True)
out = []
fixed = 0
i = 0
while i < len(lines):
    line = lines[i]
    # 模式：字符串行以「；」结尾（字符串被真实换行截断），下一行是单个 "
    if line.rstrip("\n").endswith("；") and i + 1 < len(lines) and lines[i + 1].strip() == '"':
        merged = line.rstrip("\n") + BS_N + '"' + "\n"
        out.append(merged)
        i += 2  # 跳过单独的 " 行
        fixed += 1
        continue
    out.append(line)
    i += 1

assert fixed == 2, fixed  # 两处 _MODES 说明文案
with io.open(p, "w", encoding="utf-8", newline="") as f:
    f.writelines(out)

back = io.open(p, encoding="utf-8").read()
assert marker_line not in back
import ast

ast.parse(back)
print("fixed:", fixed, "| marker removed | SYNTAX-OK")
