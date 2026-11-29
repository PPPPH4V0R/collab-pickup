# Backward-compatibility check of the contract: is every client written for
# the Milestone contract still served correctly by today's contract?
#
# It takes the Milestone openapi.json from Git (commit f255bfe) and today's
# openapi.json, and checks that nothing a Milestone client relies on is gone:
#   - no path or operation was removed
#   - no request gained a new REQUIRED field or parameter (old requests
#     would be refused), and no request field was removed
#   - no response field was removed, and none that was always present
#     became optional (old clients read them)
# Then it lists everything that was added. The report is also saved to
# compat_output.txt. Exit code 1 if anything breaks.
# Run from the project root: python scripts/compat_check.py
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MILESTONE = "f255bfe"
METHODS = {"get", "post", "put", "patch", "delete"}

old = json.loads(subprocess.run(["git", "show", f"{MILESTONE}:openapi.json"], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8",
                                check=True).stdout)
new = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
breaks, added, report = [], [], []


def operations(spec):
    return {(path, method): op for path, ops in spec["paths"].items()
            for method, op in ops.items() if method in METHODS}


def schema(spec, name):
    return spec["components"]["schemas"].get(name)


def refs(node):
    """Names of the component schemas this part of the contract points to."""
    if isinstance(node, dict):
        found = {node["$ref"].split("/")[-1]} if "$ref" in node else set()
        for value in node.values():
            found |= refs(value)
        return found
    if isinstance(node, list):
        return set().union(*map(refs, node)) if node else set()
    return set()


def closure(spec, names):
    """These schemas and every schema they contain."""
    seen, todo = set(), list(names)
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo += refs(schema(spec, name) or {})
    return seen


# ---------- operations and parameters ----------

old_ops, new_ops = operations(old), operations(new)
for key in sorted(old_ops):
    if key not in new_ops:
        breaks.append(f"operation removed: {key[1].upper()} {key[0]}")
        continue
    old_params = {(p["in"], p["name"]): p for p in old_ops[key].get("parameters", [])}
    for p in new_ops[key].get("parameters", []):
        where = f"{key[1].upper()} {key[0]}: parameter {p['in']} '{p['name']}'"
        if (p["in"], p["name"]) not in old_params:
            if p.get("required"):
                breaks.append(f"{where} is new and required")
            else:
                added.append(f"{where} (optional)")
    new_param_keys = {(p["in"], p["name"]) for p in new_ops[key].get("parameters", [])}
    for k in old_params:
        if k not in new_param_keys:
            breaks.append(f"{key[1].upper()} {key[0]}: parameter {k[0]} '{k[1]}' removed")
for key in sorted(set(new_ops) - set(old_ops)):
    added.append(f"operation {key[1].upper()} {key[0]}")

# ---------- request and response shapes ----------

request_side = closure(old, refs([op.get("requestBody", {}) for op in old_ops.values()]))
response_side = closure(old, refs([op.get("responses", {}) for op in old_ops.values()]))

for name in sorted(old["components"]["schemas"]):
    before, after = schema(old, name), schema(new, name)
    if after is None:
        breaks.append(f"schema {name} removed")
        continue
    old_props, new_props = set(before.get("properties", {})), set(after.get("properties", {}))
    old_required, new_required = set(before.get("required", [])), set(after.get("required", []))
    for field in sorted(old_props - new_props):
        breaks.append(f"{name}.{field} removed")
    for field in sorted(new_props - old_props):
        kind = "required" if field in new_required else "optional"
        if name in request_side and field in new_required:
            breaks.append(f"{name}.{field} is a new REQUIRED request field")
        else:
            added.append(f"{name}.{field} ({kind})")
    if name in request_side:
        for field in sorted((new_required - old_required) & old_props):
            breaks.append(f"{name}.{field} was optional in requests and is now required")
    if name in response_side:
        for field in sorted(old_required - new_required):
            breaks.append(f"{name}.{field} was always in responses and is now optional")
for name in sorted(set(new["components"]["schemas"]) - set(old["components"]["schemas"])):
    added.append(f"schema {name}")

# ---------- report ----------

report.append(f"Contract compatibility: Milestone ({MILESTONE}) -> current openapi.json")
report.append(f"  operations: {len(old_ops)} then, {len(new_ops)} now")
report.append("")
report.append(f"Breaking changes: {len(breaks)}")
report += [f"  ! {b}" for b in breaks] or ["  none"]
report.append("")
report.append(f"Added (backward-compatible): {len(added)}")
report += [f"  + {a}" for a in added]
report.append("")
report.append("RESULT: " + ("BACKWARD-COMPATIBLE -- every Milestone request and response still works"
                            if not breaks else "BREAKING -- see above"))
text = "\n".join(report)
print(text)
(ROOT / "compat_output.txt").write_text(text + "\n", encoding="utf-8")
sys.exit(1 if breaks else 0)
