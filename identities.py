"""Controller sandbox names and historical receipt compatibility."""
import re
import secrets

TREES = "ash birch cedar elm fir hazel holly juniper larch maple oak pine redwood spruce walnut willow".split()
WORKER = re.compile(r"codex-(?:" + "|".join(TREES) + r")-[0-9]{3}")
LEGACY = re.compile(r"trial-[0-9a-f]{12}")
PEER = re.compile(r"peer-[0-9a-f]{12}")
VERIFY = re.compile(r"verify-[a-z0-9][a-z0-9-]{0,27}-[1-9][0-9]{0,9}-(?:r[1-9][0-9]{0,5}-)?[a-f0-9]{8}")
ISOLATION = re.compile(r"isolation-[a-z]+-[0-9]{3}-[a-f0-9]{8}")


def worker(name):
    return isinstance(name, str) and bool(WORKER.fullmatch(name) or LEGACY.fullmatch(name))


def display(name):
    if LEGACY.fullmatch(name):
        return f"codex-{TREES[int(name[6], 16)]}-{int(name[7:], 16) % 1000:03d}"
    return name


def records(root, key="state"):
    return sorted(path for path in root.glob(f"*/{key}.json") if worker(path.parent.name))


def reserve(root):
    taken = {display(p.parent.name) for p in records(root)}
    for _ in range(100):
        name = f"codex-{secrets.choice(TREES)}-{secrets.randbelow(1000):03d}"
        if name in taken:
            continue
        try:
            (root / name).mkdir()
        except FileExistsError:
            continue
        return name
    raise RuntimeError("Could not reserve a unique worker name")


def verifier(repo, issue, revision=0):
    slug = re.sub("[^a-z0-9]+", "-", repo.split("/")[-1].lower()).strip("-")[:28] or "repo"
    suffix = f"r{revision}-" if revision else ""
    name = f"verify-{slug}-{issue}-{suffix}{secrets.token_hex(4)}"
    if not VERIFY.fullmatch(name):
        raise ValueError("Invalid verifier name")
    return name


def isolation(name):
    return "isolation-" + display(name)[6:] + "-" + secrets.token_hex(4)
