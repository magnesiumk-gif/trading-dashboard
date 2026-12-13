import io, re
p = "scripts/scoring.py"
s = io.open(p, encoding="utf-8").read()

# show the volume block
i = s.find("# --- 5. Volume confirmation")
j = s.find("# --- 6.")
print(s[i:j])
