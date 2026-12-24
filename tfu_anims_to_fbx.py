"""tfu_anims_to_fbx.py - batch convert Star Wars: The Force Unleashed (PC) .animations to FBX.

For every .animations file the script finds the character/vehicle .gto whose skeleton
matches the animation's bone CRCs, then writes an FBX with the skinned mesh, the skeleton
(the game's bind pose, an A-pose for humanoids) and the baked animation at 30 fps.

It reuses the decoders from the SWTFU Noesis plugin (fmt_swtfu_pc.py) and runs them
without Noesis, so keep that file next to this script (or pass --plugin).

Usage (Windows):
    python tfu_anims_to_fbx.py --anims "D:\\...\\Animations" --models "D:\\...\\Models" --out "D:\\...\\Animations\\FBX"
        (finds Blender and runs itself inside it)
    "C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe" -b --factory-startup --python tfu_anims_to_fbx.py -- [options]

Options:
    --anims DIR      folder with .animations files (searched recursively)
    --models DIR     folder with .gto models (searched recursively)
    --out DIR        output folder (default: <anims>\\FBX)
    --plugin FILE    fmt_swtfu_pc.py (default: next to this script)
    --blender EXE    blender.exe to use when started with plain Python
    --no-mesh        skeleton + animation only (much faster, smaller files)
    --overwrite      convert again even if the .fbx exists (default: skip existing, so you can resume)
    --filter TEXT    only animations whose file name contains TEXT (e.g. felWar)
    --model NAME     force one .gto for every animation (file name, e.g. mb_felucianWarrior.gto)
    --part I/N       convert every N-th file starting at I (run N copies in parallel: 1/4 2/4 3/4 4/4)
    --limit N        stop after N conversions
    --rotation-mode native|dll_inverse   quaternion convention (default native = feet stay planted)

Outputs in --out: <animation>.fbx, _skeleton_index.json (model cache), _report.tsv (what was used
for every file, frame count, rest pose, errors).
"""
import os, sys, json, math, time, glob, types, re, importlib.util, subprocess, argparse, traceback

HERE = os.path.dirname(os.path.abspath(__file__))


def parse_args(argv):
    p = argparse.ArgumentParser(description="TFU (PC) .animations -> FBX")
    p.add_argument("--anims", required=True)
    p.add_argument("--models", required=True)
    p.add_argument("--out", default="")
    p.add_argument("--plugin", default=os.path.join(HERE, "fmt_swtfu_pc.py"))
    p.add_argument("--blender", default="")
    p.add_argument("--no-mesh", action="store_true")
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--filter", default="")
    p.add_argument("--model", default="")
    p.add_argument("--part", default="1/1")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--rotation-mode", default="native", choices=("native", "dll_inverse"))
    a = p.parse_args(argv)
    if not a.out:
        a.out = os.path.join(a.anims, "FBX")
    return a


# ----------------------------------------------------------------------------- launcher
def find_blender():
    cands = []
    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        if root:
            cands += glob.glob(os.path.join(root, "Blender Foundation", "*", "blender.exe"))
            cands += glob.glob(os.path.join(root, "Steam", "steamapps", "common", "Blender", "blender.exe"))
    la = os.environ.get("LOCALAPPDATA")
    if la:
        cands += glob.glob(os.path.join(la, "Programs", "Blender Foundation", "*", "blender.exe"))

    def ver(p):
        return [int(x) for x in re.findall(r"\d+", os.path.basename(os.path.dirname(p)))] or [0]
    cands.sort(key=ver, reverse=True)
    return cands[0] if cands else None


try:
    import bpy  # noqa
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False

if not IN_BLENDER:
    args = parse_args(sys.argv[1:])
    exe = args.blender or find_blender()
    if not exe:
        sys.exit("Blender not found - pass --blender \"C:\\...\\blender.exe\" (Blender 3.6 or newer).")
    print("Running inside", exe)
    sys.exit(subprocess.call([exe, "-b", "--factory-startup", "--python", os.path.abspath(__file__), "--"] + sys.argv[1:]))

# ============================================================================= inside Blender
import bpy
import numpy as np
from mathutils import Matrix

ARGS = parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
os.makedirs(ARGS.out, exist_ok=True)


# ----------------------------------------------------------------------------- Noesis stubs
def install_noesis_stubs():
    noesis = types.ModuleType("noesis")
    for k, v in dict(OPTFLAG_WANTARG=1, RPGEODATA_FLOAT=0, RPGEODATA_UBYTE=1, RPGEODATA_USHORT=2, RPGEO_TRIANGLE=3).items():
        setattr(noesis, k, v)
    noesis._opts = {}
    noesis.optWasInvoked = lambda n: n in noesis._opts
    noesis.optGetArg = lambda n: noesis._opts.get(n)
    noesis.getSelectedDirectory = lambda: ""
    noesis.getSelectedFile = lambda: ""
    noesis.__getattr__ = lambda n: (lambda *a, **k: 1)

    rapi = types.ModuleType("rapi")
    st = {"binds": {}, "name": "", "mat": "", "meshes": [], "last": ""}
    rapi._state = st

    def bind(kind):
        def f(buf, typ, stride, ofs=0, n=None):
            st["binds"][kind] = (bytes(buf), typ, stride, ofs, n)
        return f
    rapi.rpgBindPositionBuffer = bind("pos")
    rapi.rpgBindPositionBufferOfs = bind("pos")
    rapi.rpgBindNormalBuffer = bind("nrm")
    rapi.rpgBindNormalBufferOfs = bind("nrm")
    rapi.rpgBindUV1Buffer = bind("uv")
    rapi.rpgBindUV1BufferOfs = bind("uv")
    rapi.rpgBindBoneIndexBufferOfs = bind("bidx")
    rapi.rpgBindBoneWeightBufferOfs = bind("bw")
    rapi.rpgClearBufferBinds = lambda *a: st["binds"].clear()
    rapi.rpgCreateContext = lambda *a: st["binds"].clear() or 1
    rapi.rpgSetName = lambda n: st.__setitem__("name", n)
    rapi.rpgSetMaterial = lambda m: st.__setitem__("mat", m)
    rapi.rpgGetVertexCount = lambda: 0
    rapi.getLastCheckedName = lambda: st["last"]
    rapi.getInputName = lambda: st["last"]
    rapi.getDirForFilePath = lambda p: os.path.dirname(p) + os.sep
    rapi.getLocalFileName = lambda p: os.path.basename(p)
    rapi.checkFileExt = lambda p, e: p.lower().endswith(e.lower())

    def read(kind, count, comps):
        if kind not in st["binds"]:
            return None
        buf, typ, stride, ofs, n = st["binds"][kind]
        n = n or comps
        dt = {0: "<f4", 1: "u1", 2: "<u2"}[typ]
        isz = {0: 4, 1: 1, 2: 2}[typ]
        count = min(count, max(0, (len(buf) - ofs - isz * n) // stride + 1)) if stride else 0
        if count <= 0:
            return None
        raw = np.frombuffer(buf, np.uint8)
        idx = (ofs + np.arange(count)[:, None] * stride + np.arange(n * isz)[None, :])
        return raw[idx].copy().view(dt).reshape(count, n)

    def commit(idx, typ, count, prim, *a):
        dt = {2: "<u2", 1: "u1"}.get(typ, "<u4")
        ind = np.frombuffer(idx, dt, count).astype(np.int64)
        nv = int(ind.max()) + 1 if len(ind) else 0
        st["meshes"].append(dict(name=st["name"], material=st["mat"], idx=ind,
                                 pos=read("pos", nv, 3), nrm=read("nrm", nv, 3), uv=read("uv", nv, 2),
                                 bidx=read("bidx", nv, 0), bw=read("bw", nv, 0)))
    rapi.rpgCommitTriangles = commit

    class Mdl(object):
        def __init__(self):
            self.bones, self.anims = [], []

        def setBones(self, b):
            self.bones = b

        def setAnims(self, a):
            self.anims = a

        def __getattr__(self, n):
            return lambda *a, **k: None
    rapi.rpgConstructModel = lambda: Mdl()
    rapi.__getattr__ = lambda n: (lambda *a, **k: None)

    inc = types.ModuleType("inc_noesis")

    class NoeVec3(list):
        def __init__(self, v=(0, 0, 0)):
            super().__init__(v)

    class NoeMat43(list):
        def __init__(self, rows=None):
            super().__init__(rows or [])

    class NoeBone(object):
        def __init__(self, index, name, mat, parentName=None, parentIndex=-1):
            self.index, self.name, self._matrix, self.parentIndex = index, name, mat, parentIndex

    class NoeAnim(object):
        def __init__(self, name, bones, numFrames, frameMats, frameRate=30):
            self.name, self.numFrames, self.frameMats = name, numFrames, frameMats

    class Dummy(object):
        def __init__(self, *a, **k):
            pass

        def __getattr__(self, n):
            return lambda *a, **k: None
    for k, v in dict(NoeVec3=NoeVec3, NoeVec4=NoeVec3, NoeMat43=NoeMat43, NoeBone=NoeBone, NoeAnim=NoeAnim,
                     NoeModelMaterials=Dummy, NoeMaterial=Dummy, NoeTexture=Dummy, NoeMorphFrame=Dummy,
                     NoesisTypes=Dummy, NoeQuat=NoeVec3).items():
        setattr(inc, k, v)
    inc.__all__ = [k for k in dir(inc) if not k.startswith("_")]
    sys.modules["noesis"], sys.modules["rapi"], sys.modules["inc_noesis"] = noesis, rapi, inc
    return rapi


RAPI = install_noesis_stubs()
if not os.path.exists(ARGS.plugin):
    sys.exit("fmt_swtfu_pc.py not found (%s) - put it next to this script or pass --plugin" % ARGS.plugin)
spec = importlib.util.spec_from_file_location("fmt_swtfu_pc", ARGS.plugin)
F = importlib.util.module_from_spec(spec)
_stdout = sys.stdout
spec.loader.exec_module(F)


def log(*a):
    print(*a, flush=True)


# ----------------------------------------------------------------------------- model index
def is_lod(name):
    return re.search(r"_lod\d+$", os.path.splitext(name)[0].lower()) is not None


def build_model_index():
    cache = os.path.join(ARGS.out, "_skeleton_index.json")
    files = [f for f in glob.glob(os.path.join(ARGS.models, "**", "*.gto"), recursive=True) if not is_lod(f)]
    old = {}
    if os.path.exists(cache):
        try:
            old = {e["path"]: e for e in json.load(open(cache, encoding="utf-8"))}
        except Exception:
            old = {}
    out = []
    t0 = time.time()
    for i, f in enumerate(files):
        mt = os.path.getmtime(f)
        e = old.get(f)
        if e and abs(e.get("mtime", 0) - mt) < 1:
            if e.get("crcs"):
                out.append(e)
            continue
        e = {"path": f, "mtime": mt, "crcs": [], "names": []}
        try:
            data = open(f, "rb").read()
            if b"Skeleton" in data and b"BoneCRCs" in data:
                gto = F.PackedGto(data)
                sk = F._build_skeleton_info(gto, False)
                if sk is not None and sk.names:
                    e["crcs"] = [int(c) for c in sk.crcs]
                    e["names"] = list(sk.names)
        except Exception as ex:
            e["error"] = str(ex)
        old[f] = e
        if e["crcs"]:
            out.append(e)
        if i % 500 == 0:
            log("  indexing models %d/%d (%d skeletons, %.0fs)" % (i, len(files), len(out), time.time() - t0))
    json.dump(list(old.values()), open(cache, "w", encoding="utf-8"))
    log("%d skeletal models in %s" % (len(out), ARGS.models))
    return out


def tokens(s):
    s = os.path.splitext(os.path.basename(s))[0]
    s = re.sub(r"([a-z])([A-Z])", r"\1_\2", s)
    return [t for t in re.split(r"[^A-Za-z0-9]+", s.lower()) if t]


class Matcher(object):
    def __init__(self, models):
        self.models = models
        self.by_crc = {}
        for mi, m in enumerate(models):
            for c in set(m["crcs"]):
                self.by_crc.setdefault(c, []).append(mi)
        self.stem = [os.path.splitext(os.path.basename(m["path"]))[0].lower() for m in models]
        self.forced = None
        if ARGS.model:
            want = os.path.basename(ARGS.model).lower()
            for mi, m in enumerate(models):
                if os.path.basename(m["path"]).lower() == want:
                    self.forced = mi

    def best(self, anim_name, crcs):
        if self.forced is not None:
            return self.forced, 1.0
        crcs = set(crcs)
        counts = {}
        for c in crcs:
            for mi in self.by_crc.get(c, ()):
                counts[mi] = counts.get(mi, 0) + 1
        if not counts:
            return None, 0.0
        atok = anim_name.lower().split("_")
        char = atok[0] if atok else ""
        rig = atok[1] if len(atok) > 1 else ""
        best, best_score = None, -1e9
        top = max(counts.values())
        for mi, n in counts.items():
            if n < top * 0.9:
                continue
            st = self.stem[mi]
            score = 100.0 * n / len(crcs)
            if char and char in st:
                score += 20
            elif char and any(st.startswith(rig + "_" + x) for x in (char[:3],)):
                score += 10
            if rig and st.startswith(rig + "_"):
                score += 5
            score -= 0.05 * (len(self.models[mi]["crcs"]) - n)      # fewer unused bones
            score -= 0.001 * len(st)
            if score > best_score:
                best, best_score = mi, score
        return best, counts[best] / float(len(crcs))


# ----------------------------------------------------------------------------- per model data
_model_cache = {}


def model_data(path):
    if path in _model_cache:
        return _model_cache[path]
    if len(_model_cache) > 24:
        _model_cache.clear()
    gto = F.PackedGto(open(path, "rb").read())
    sk = F._build_skeleton_info(gto, False)
    meshes = []
    if not ARGS.no_mesh:
        RAPI._state["meshes"] = []
        RAPI._state["last"] = path
        mdls = []
        try:
            F._load_gto_model_from_parsed(gto, mdls, None)
        except Exception as ex:
            log("    mesh load failed: %s" % ex)
        meshes = [m for m in RAPI._state["meshes"] if m["pos"] is not None and len(m["idx"]) >= 3]
    _model_cache[path] = (sk, meshes)
    return sk, meshes


# ----------------------------------------------------------------------------- frames
def local_frames(sk, anim):
    """per frame, per bone local 4x4 (row-vector, translation in row 3)."""
    nb = len(sk.names)
    out = []
    bind_pos = [F._mat44_to_translation(m) for m in sk.local_mats]
    bind_rot = [F._mat44_to_quat(m) for m in sk.local_mats]
    tracks = [anim.tracks_by_crc_multi.get(int(sk.crcs[i]), []) for i in range(nb)]
    for fr in range(max(1, anim.frame_count)):
        row = []
        for i in range(nb):
            L = sk.local_mats[i]
            if tracks[i]:
                pos, rot, hp, hr = F._sample_track_group(tracks[i], fr, bind_pos[i], bind_rot[i])
                if not hp:
                    pos = bind_pos[i]
                if hr:
                    L = (F._quat_to_mat44_row_vector(rot, pos) if ARGS.rotation_mode == "native"
                         else F._anim_quat_to_mat44_row_vector(rot, pos))
                else:
                    L = F._mat44_with_translation(L, pos)
            row.append(L)
        out.append(row)
    return out


C = Matrix(((1, 0, 0, 0), (0, 0, -1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))   # game Y-up -> Blender Z-up
Ci = C.inverted()


def to_blender(m):
    M = Matrix(((m[0][0], m[1][0], m[2][0], m[3][0]),
                (m[0][1], m[1][1], m[2][1], m[3][1]),
                (m[0][2], m[1][2], m[2][2], m[3][2]),
                (0, 0, 0, 1)))
    return C @ M @ Ci


def ortho(M):
    l, r, s = M.decompose()
    return Matrix.LocRotScale(l, r, None)


def rest_pose_label(sk):
    """Describe the bind pose from the upper-arm elevation."""
    names = [n.lower() for n in sk.names]
    for side in ("l", "r", "left", "right"):
        for up in ("upperarm", "uparm", "arm"):
            for i, n in enumerate(names):
                if n.startswith(side + up):
                    kids = [k for k in range(len(names)) if sk.parents[k] == i and ("lowerarm" in names[k] or "forearm" in names[k] or "elbow" in names[k])]
                    if not kids:
                        continue
                    a = sk.global_mats[i][3]
                    b = sk.global_mats[kids[0]][3]
                    d = [b[k] - a[k] for k in range(3)]
                    ln = math.sqrt(sum(x * x for x in d)) or 1
                    elev = math.degrees(math.asin(max(-1, min(1, d[1] / ln))))
                    kind = "T-pose" if elev > -20 else ("A-pose" if elev > -70 else "arms down")
                    return "%s (upper arm %.0f deg)" % (kind, elev)
    return "non-humanoid bind pose"


# ----------------------------------------------------------------------------- Blender scene
def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def fcurve(act, arm, dp, k, group):
    if hasattr(act, "fcurve_ensure_for_datablock"):          # Blender 4.4+ layered actions
        return act.fcurve_ensure_for_datablock(arm, dp, index=k, group_name=group)
    return act.fcurves.new(dp, index=k, action_group=group)


def build_and_export(anim, sk, meshes, frames, out_path):
    reset_scene()
    sc = bpy.context.scene
    nb = len(sk.names)
    bind = [ortho(to_blender(sk.global_mats[i])) for i in range(nb)]
    arm_d = bpy.data.armatures.new(anim.name + "_skeleton")
    arm = bpy.data.objects.new(anim.name, arm_d)
    sc.collection.objects.link(arm)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    pts = [m.translation for m in bind]
    size = max(max(p[k] for p in pts) - min(p[k] for p in pts) for k in range(3)) or 1.0
    kids = {i: [] for i in range(nb)}
    for i in range(nb):
        if sk.parents[i] >= 0:
            kids[sk.parents[i]].append(i)
    ebs = []
    used = set()
    for i in range(nb):
        nm = sk.names[i]
        while nm in used:
            nm += "_"
        used.add(nm)
        eb = arm_d.edit_bones.new(nm)
        ch = [(bind[c].translation - bind[i].translation).length for c in kids[i]]
        ch = [x for x in ch if x > 1e-4]
        ln = max(min(ch), size * 0.005) if ch else size * 0.03
        eb.head, eb.tail = (0, 0, 0), (0, ln, 0)
        eb.matrix = bind[i]
        ebs.append(eb)
    for i in range(nb):
        if sk.parents[i] >= 0:
            ebs[i].parent = ebs[sk.parents[i]]
    bone_names = [eb.name for eb in ebs]
    bpy.ops.object.mode_set(mode="OBJECT")

    for mi, m in enumerate(meshes):
        pos = m["pos"].astype(np.float64)
        nv = len(pos)
        idx = m["idx"]
        idx = idx[: len(idx) // 3 * 3]
        if nv == 0 or len(idx) == 0 or idx.max() >= nv:
            continue
        me = bpy.data.meshes.new((m["name"] or "mesh%d" % mi)[:60])
        v = np.empty((nv, 3))
        v[:, 0], v[:, 1], v[:, 2] = pos[:, 0], -pos[:, 2], pos[:, 1]
        nt = len(idx) // 3
        me.vertices.add(nv)
        me.vertices.foreach_set("co", v.ravel())
        me.loops.add(nt * 3)
        me.loops.foreach_set("vertex_index", idx.astype(np.int32))
        me.polygons.add(nt)
        me.polygons.foreach_set("loop_start", np.arange(0, nt * 3, 3, dtype=np.int32))
        if bpy.app.version < (4, 0):
            me.polygons.foreach_set("loop_total", np.full(nt, 3, np.int32))
        if m["uv"] is not None and len(m["uv"]) == nv:
            uv = m["uv"].astype(np.float64).copy()
            uv[:, 1] = 1 - uv[:, 1]
            me.uv_layers.new(name="UVMap").data.foreach_set("uv", uv[idx].ravel())
        me.validate()
        me.update()
        ob = bpy.data.objects.new(me.name, me)
        sc.collection.objects.link(ob)
        ob.parent = arm
        if m["bidx"] is not None and m["bw"] is not None:
            groups = {}
            bi, bw = m["bidx"], m["bw"]
            for vi in range(min(nv, len(bi), len(bw))):
                for j, w in zip(bi[vi], bw[vi]):
                    if w > 0 and j < nb:
                        g = groups.get(int(j))
                        if g is None:
                            g = groups[int(j)] = ob.vertex_groups.new(name=bone_names[int(j)])
                        g.add([vi], float(w), "ADD")
        mod = ob.modifiers.new("Armature", "ARMATURE")
        mod.object = arm

    nf = len(frames)
    sc.render.fps = 30
    sc.frame_start, sc.frame_end = 0, max(0, nf - 1)
    act = bpy.data.actions.new(anim.name)
    arm.animation_data_create()
    arm.animation_data.action = act
    if hasattr(arm.animation_data, "action_slot") and arm.animation_data.action_slot is None:
        try:
            arm.animation_data.action_slot = act.slots.new(id_type="OBJECT", name=arm.name)
        except Exception:
            pass
    bind_local = [(bind[sk.parents[i]].inverted() @ bind[i]) if sk.parents[i] >= 0 else bind[i] for i in range(nb)]
    bind_local_inv = [m.inverted() for m in bind_local]
    vals = [np.zeros((nf, 10)) for _ in range(nb)]
    prevq = [None] * nb
    for f in range(nf):
        G = [None] * nb
        for i in range(nb):
            L = frames[f][i]
            p = sk.parents[i]
            G[i] = L if p < 0 else F._mat44_mul(L, G[p])
        Gb = [to_blender(g) for g in G]
        for i in range(nb):
            p = sk.parents[i]
            loc = (Gb[p].inverted() @ Gb[i]) if p >= 0 else Gb[i]
            l, q, s = (bind_local_inv[i] @ loc).decompose()
            if prevq[i] is not None and prevq[i].dot(q) < 0:
                q = -q
            prevq[i] = q
            vals[i][f] = (l.x, l.y, l.z, q.w, q.x, q.y, q.z, s.x, s.y, s.z)
    for pb in arm.pose.bones:
        pb.rotation_mode = "QUATERNION"
    fr = np.arange(nf, dtype=np.float64)
    for i, bn in enumerate(bone_names):
        for path, cols in (("location", (0, 1, 2)), ("rotation_quaternion", (3, 4, 5, 6)), ("scale", (7, 8, 9))):
            dp = 'pose.bones["%s"].%s' % (bn.replace('"', '\\"'), path)
            for k, c in enumerate(cols):
                fc = fcurve(act, arm, dp, k, bn)
                fc.keyframe_points.add(nf)
                co = np.empty(nf * 2)
                co[0::2], co[1::2] = fr, vals[i][:, c]
                fc.keyframe_points.foreach_set("co", co)
                fc.update()
    bpy.ops.export_scene.fbx(filepath=out_path, use_selection=False, add_leaf_bones=False,
                             object_types={"ARMATURE", "MESH"}, bake_anim=True, bake_anim_use_all_actions=False,
                             bake_anim_use_nla_strips=False, bake_anim_simplify_factor=0.0,
                             bake_anim_force_startend_keying=True)


# ----------------------------------------------------------------------------- main
def main():
    t0 = time.time()
    models = build_model_index()
    if not models:
        sys.exit("no skeletal .gto models found in %s" % ARGS.models)
    matcher = Matcher(models)
    files = sorted(glob.glob(os.path.join(ARGS.anims, "**", "*.animations"), recursive=True))
    files = [f for f in files if os.path.normcase(os.path.abspath(ARGS.out)) not in os.path.normcase(os.path.abspath(f))]
    if ARGS.filter:
        files = [f for f in files if ARGS.filter.lower() in os.path.basename(f).lower()]
    try:
        pi, pn = [int(x) for x in ARGS.part.split("/")]
    except ValueError:
        pi, pn = 1, 1
    files = files[pi - 1::pn]
    log("%d animation files to check" % len(files))
    report_path = os.path.join(ARGS.out, "_report%s.tsv" % ("" if pn == 1 else "_%dof%d" % (pi, pn)))
    new_report = not os.path.exists(report_path)
    rep = open(report_path, "a", encoding="utf-8")
    if new_report:
        rep.write("animation\tstatus\tmodel\tbones_matched\tframes\tseconds\trest_pose\tnote\n")
    done = skipped = failed = 0
    for n, f in enumerate(files):
        stem = os.path.splitext(os.path.basename(f))[0]
        out_path = os.path.join(ARGS.out, stem + ".fbx")
        if os.path.exists(out_path) and not ARGS.overwrite:
            skipped += 1
            continue
        try:
            anim = F._parse_swtfu_anim(open(f, "rb").read())
            crcs = [t.bone_crc for t in anim.tracks]
            mi, frac = matcher.best(anim.name or stem, crcs)
            if mi is None or frac < 0.5:
                rep.write("%s\tno_model\t%s\t%.2f\t%d\t%.2f\t\tno skeleton matches the bone CRCs\n" % (
                    stem, os.path.basename(models[mi]["path"]) if mi is not None else "", frac, anim.frame_count, anim.duration))
                failed += 1
                continue
            mpath = models[mi]["path"]
            sk, meshes = model_data(mpath)
            frames = local_frames(sk, anim)
            build_and_export(anim, sk, meshes, frames, out_path)
            rep.write("%s\tok\t%s\t%.2f\t%d\t%.2f\t%s\t\n" % (stem, os.path.basename(mpath), frac, len(frames), anim.duration, rest_pose_label(sk)))
            done += 1
            log("[%d/%d] %s -> %s (%d frames, %.0f%% bones)" % (n + 1, len(files), stem, os.path.basename(mpath), len(frames), frac * 100))
        except Exception as ex:
            failed += 1
            rep.write("%s\terror\t\t\t\t\t\t%s\n" % (stem, str(ex).replace("\t", " ").replace("\n", " ")))
            log("[%d/%d] %s FAILED: %s" % (n + 1, len(files), stem, ex))
            traceback.print_exc()
        rep.flush()
        if ARGS.limit and done >= ARGS.limit:
            break
    rep.close()
    log("converted %d, skipped (already done) %d, failed/unmatched %d in %.0f min - see %s" % (
        done, skipped, failed, (time.time() - t0) / 60, report_path))


main()
