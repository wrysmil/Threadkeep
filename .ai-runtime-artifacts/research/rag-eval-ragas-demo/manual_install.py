"""Manual pip-free installer: resolve ragas deps from PyPI, download wheels, extract into venv.

Runs under the SYSTEM python (only needs stdlib + pip._vendor.packaging for version/tag logic).
Never invokes pip. Writes go to the venv's site-packages as plain files.
"""
import json
import os
import re
import sys
import time
import urllib.request
import zipfile

try:
    from pip._vendor.packaging.markers import Marker
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.tags import sys_tags
    from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename
    from pip._vendor.packaging.version import Version, InvalidVersion
except ImportError:
    print("FATAL: pip._vendor.packaging unavailable", file=sys.stderr)
    sys.exit(2)

VENV_SP = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".venv", "Lib", "site-packages")
WHEELS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wheels")
PYPI = "https://pypi.org/pypi/{}/json"
# 大文件走清华镜像（同 /packages/ 路径树），失败回退 pythonhosted 原站
MIRROR_HOST = "https://pypi.tuna.tsinghua.edu.cn"
ORIG_HOST = "https://files.pythonhosted.org"
UA = {"User-Agent": "threadkeep-eval-installer/0.1"}
VALID_TAGS = set(sys_tags())

# Root set: ragas 0.4.4 base deps (extras excluded) — already extracted into venv.
ROOTS = [
    "numpy<3.0.0,>=1.21.0", "datasets>=4.0.0", "tiktoken", "pydantic>=2.0.0",
    "nest-asyncio", "appdirs", "diskcache>=5.6.3", "typer", "rich",
    "openai>=1.0.0", "tqdm", "instructor", "pillow>=10.4.0", "networkx",
    "scikit-network", "requests", "tenacity", "langchain", "langchain-core",
    "langchain-community", "langchain_openai",
]

installed = {}   # canonical name -> Version (from dist-info on disk)
stats = {"installed": [], "skipped": [], "failed": []}


def load_installed():
    if not os.path.isdir(VENV_SP):
        print("FATAL: venv site-packages missing", file=sys.stderr)
        sys.exit(2)
    for entry in os.listdir(VENV_SP):
        if entry.endswith(".dist-info"):
            meta = os.path.join(VENV_SP, entry, "METADATA")
            name = ver = None
            with open(meta, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("Name:"):
                        name = line.split(":", 1)[1].strip()
                    elif line.startswith("Version:"):
                        ver = line.split(":", 1)[1].strip()
                    if name and ver:
                        break
            if name and ver:
                try:
                    installed[canonicalize_name(name)] = Version(ver)
                except InvalidVersion:
                    pass


def marker_ok(req: Requirement) -> bool:
    if req.marker is None:
        return True
    env = {"python_version": ".".join(map(str, sys.version_info[:2])),
           "python_full_version": ".".join(map(str, sys.version_info[:3])),
           "sys_platform": sys.platform, "platform_system": "Windows",
           "platform_machine": "amd64", "extra": "", "implementation_name": "cpython"}
    try:
        return req.marker.evaluate(env)
    except Exception:
        return True  # be permissive on exotic markers


def fetch_json(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.loads(r.read())
        except Exception as e:
            if i == tries - 1:
                raise
            time.sleep(1.5 * (i + 1))


def pick_version(name, spec):
    meta = fetch_json(PYPI.format(name))
    releases = []
    for vs, files in meta["releases"].items():
        try:
            v = Version(vs)
        except InvalidVersion:
            continue
        if files:
            releases.append(v)
    releases.sort(reverse=True)
    candidates = [v for v in releases if v in spec]
    if not candidates:
        raise RuntimeError(f"no version of {name} satisfies {spec}")
    for v in candidates:  # newest first; skip prereleases unless nothing else
        if not v.is_prerelease or v == candidates[-1]:
            return v
    return candidates[0]


def pick_wheel(meta, name, version):
    files = [f for f in meta["urls"] if f["packagetype"] == "bdist_wheel"]
    scored = []
    for f in files:
        fn = f["filename"]
        try:
            wname, wver, _build, tags = parse_wheel_filename(fn)
        except Exception:
            continue
        if canonicalize_name(str(wname)) != canonicalize_name(name) or wver != version:
            continue
        best_rank = None
        for t in tags:
            if t in VALID_TAGS:
                rank = list(sys_tags()).index(t)
                if best_rank is None or rank < best_rank:
                    best_rank = rank
        if best_rank is not None:
            scored.append((best_rank, f))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0])
    return scored[0][1]


def download(url, dest, tries=3):
    urls = []
    if url.startswith(ORIG_HOST):
        urls.append(MIRROR_HOST + url[len(ORIG_HOST):])
    urls.append(url)
    last_err = None
    for u in urls:
        for i in range(tries):
            try:
                t0 = time.time()
                with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=120) as r:
                    data = r.read()
                with open(dest, "wb") as f:
                    f.write(data)
                kb = len(data) // 1024
                print(f"      dl {kb} KB in {time.time()-t0:.1f}s  ({u.split('/')[2]})",
                      flush=True)
                return data
            except Exception as e:
                last_err = e
                time.sleep(1.5 * (i + 1))
    raise last_err


def extract_wheel(path, dest):
    z = zipfile.ZipFile(path)
    count = 0
    for n in z.namelist():
        parts = n.split("/")
        if parts[0].endswith(".data"):
            if len(parts) >= 3 and parts[1] in ("purelib", "platlib"):
                target = os.path.join(dest, *parts[2:])
            else:
                continue  # scripts/data dirs not needed
        else:
            target = os.path.join(dest, *parts)
        if n.endswith("/"):
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with z.open(n) as src, open(target, "wb") as out:
            out.write(src.read())
        count += 1
    z.close()
    return count


def resolve(req_str, depth=0, seen=None):
    if seen is None:
        seen = set()
    if depth > 12:
        return
    try:
        req = Requirement(req_str)
    except Exception as e:
        stats["failed"].append((req_str, f"unparseable: {e}"))
        return
    if not marker_ok(req):
        stats["skipped"].append((req_str, "marker false"))
        return
    name = canonicalize_name(req.name)
    if name in installed and req.specifier.contains(str(installed[name]), prereleases=True):
        return  # already satisfied
    if (name, str(req.specifier)) in seen:
        return
    seen.add((name, str(req.specifier)))
    print(f"{'  ' * min(depth, 4)}-> {req_str}")
    try:
        version = pick_version(name, req.specifier)
        meta = fetch_json(PYPI.format(f"{name}/{version}"))
        wheel = pick_wheel(meta, name, version)
        if wheel is None:
            stats["failed"].append((req_str, f"no compatible wheel for {name}=={version}"))
            print(f"{'  ' * min(depth, 4)}   !! no compatible wheel: {name} {version}")
            return
        os.makedirs(WHEELS_DIR, exist_ok=True)
        wpath = os.path.join(WHEELS_DIR, wheel["filename"])
        if not os.path.exists(wpath) or os.path.getsize(wpath) != wheel["size"]:
            download(wheel["url"], wpath)
        n = extract_wheel(wpath, VENV_SP)
        installed[name] = version
        stats["installed"].append((name, str(version), wheel["filename"], n))
        print(f"{'  ' * min(depth, 4)}   == {wheel['filename']} ({wheel['size'] // 1024} KB, {n} files)")
        for dep in meta["info"]["requires_dist"] or []:
            resolve(dep, depth + 1, seen)
    except Exception as e:
        stats["failed"].append((req_str, str(e)))
        print(f"{'  ' * min(depth, 4)}   !! FAILED {req_str}: {e}")


if __name__ == "__main__":
    load_installed()
    print(f"site-packages has {len(installed)} dist-info entries initially")
    for r in ROOTS:
        resolve(r)
    print("\n===== SUMMARY =====")
    print(f"installed: {len(stats['installed'])}")
    for name, ver, fn, n in stats["installed"]:
        print(f"  + {name}=={ver}  [{fn}]")
    print(f"skipped (marker): {len(stats['skipped'])}")
    print(f"failed: {len(stats['failed'])}")
    for req, err in stats["failed"]:
        print(f"  !! {req}: {err}")
