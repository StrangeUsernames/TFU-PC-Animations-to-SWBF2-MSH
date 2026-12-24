"""fbx_to_swbf_msh.py - convert FBX animations (e.g. the ones made by tfu_anims_to_fbx.py) to
Star Wars Battlefront II animation .msh files for ZenAsset / munge_animation.

Two kinds of output, picked per file automatically:
  * humanoid  - the animation is retargeted onto the stock SWBF2 soldier skeleton
                (human_0 basepose: bone_root, bone_a_spine ... bone_l_hand, hp_weapons, with the
                hidden root_*/eff_* helper bones). Ready to drop into a SoldierAnimationBank folder.
  * native    - anything that is not a biped (vehicles, walkers, creatures, props): the FBX's own
                skeleton is written as the .msh hierarchy with the animation on it, so it plays
                on a model rigged with the same bone names.

A-pose / T-pose (--pose):
  The TFU rigs are bound in an A-pose (arms ~50 deg down), the stock SWBF2 soldier in a T-pose.
  The retarget always matches the source rest pose to the target rest pose bone by bone, so the
  animation itself looks the same either way. --pose picks the skeleton the .msh files (and the
  basepose.msh written next to them) are built on:
     tpose  - stock human_0 basepose (default; works with every stock-rigged soldier model)
     apose  - same skeleton with the upper arms lowered by --apose-angle (default: the source
              rig's own arm angle), for models you rigged in an A-pose, e.g. ported TFU characters
  --source-pose auto|apose|tpose tells the converter what pose the FBX rest is in, if it cannot
  tell (auto measures the upper-arm angle).

Usage (Windows):
    python fbx_to_swbf_msh.py --in "D:\\...\\Animations\\FBX" --out "D:\\...\\Animations\\MSH"
    options:
      --pose tpose|apose            skeleton/basepose of the output (default tpose)
      --apose-angle DEG             arm angle below horizontal for --pose apose (default: from source)
      --source-pose auto|apose|tpose
      --mode auto|humanoid|native   force one kind of output
      --basepose FILE               SWBF skeleton to retarget onto
                                    (default C:\\BF2_ModTools\\assets\\Animations\\SoldierAnimationBank\\human_0\\basepose.msh)
      --template FILE               stock animation .msh whose MSH2/SKL2/BLN2 chunks are reused
                                    (default: first animation .msh next to the basepose)
      --scale auto|N                root motion scale (auto = SWBF hip height / source hip height)
      --root-motion inplace|lock|dummyroot|keep   (humanoids, default inplace)
                    inplace   - the character stays on its spot: the hips' travel across the ground
                                (lunges, dashes) is removed, steps and body sway are kept
                    lock      - hips never move horizontally at all
                    dummyroot - travel moved onto dummyroot, like the stock run/walk cycles
                    keep      - hip motion exactly as in the FBX (the character drifts away)
      --root-window SEC             how slow a hip movement counts as travel (default 0.5)
      --in-place                    native mode (vehicles/creatures): remove root bone travel
      --fps N                       output frame rate (default: the FBX's, usually 30)
      --filter TEXT, --overwrite, --part I/N, --limit N, --blender EXE
Needs Blender 3.6+ (only to read the FBX files); started with plain Python it finds Blender and
runs itself inside it.
"""
import os, sys, struct, math, glob, re, json, time, argparse, subprocess, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
DEF_BASEPOSE = r"C:\BF2_ModTools\assets\Animations\SoldierAnimationBank\human_0\basepose.msh"


def parse_args(argv):
    p = argparse.ArgumentParser(description="FBX animations -> SWBF2 animation .msh")
    p.add_argument("--in", dest="inp", required=True)
    p.add_argument("--out", default="")
    p.add_argument("--pose", default="tpose", choices=("tpose", "apose"))
    p.add_argument("--apose-angle", type=float, default=None)
    p.add_argument("--source-pose", default="auto", choices=("auto", "apose", "tpose"))
    p.add_argument("--mode", default="auto", choices=("auto", "humanoid", "native"))
    p.add_argument("--basepose", default=DEF_BASEPOSE)
    p.add_argument("--template", default="")
    p.add_argument("--scale", default="auto")
    p.add_argument("--in-place", action="store_true", help="native mode: remove the root bone's horizontal motion")
    p.add_argument("--root-motion", default="inplace", choices=("inplace", "lock", "dummyroot", "keep"))
    p.add_argument("--root-window", type=float, default=0.5)
    p.add_argument("--fps", type=float, default=0)
    p.add_argument("--filter", default="")
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--part", default="1/1")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--blender", default="")
    a = p.parse_args(argv)
    if not a.out:
        a.out = os.path.join(os.path.dirname(os.path.abspath(a.inp)) if os.path.isfile(a.inp) else a.inp.rstrip("\\/") + ("_msh" if a.pose == "tpose" else "_msh_apose"))
    return a


# ============================================================================ launcher
try:
    import bpy  # noqa
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False


def find_blender():
    c = []
    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        if root:
            c += glob.glob(os.path.join(root, "Blender Foundation", "*", "blender.exe"))
            c += glob.glob(os.path.join(root, "Steam", "steamapps", "common", "Blender", "blender.exe"))
    if os.environ.get("LOCALAPPDATA"):
        c += glob.glob(os.path.join(os.environ["LOCALAPPDATA"], "Programs", "Blender Foundation", "*", "blender.exe"))
    c.sort(key=lambda p: [int(x) for x in re.findall(r"\d+", os.path.basename(os.path.dirname(p)))] or [0], reverse=True)
    return c[0] if c else None


if not IN_BLENDER:
    a = parse_args(sys.argv[1:])
    exe = a.blender or find_blender()
    if not exe:
        sys.exit('Blender not found - pass --blender "C:\\...\\blender.exe"')
    sys.exit(subprocess.call([exe, "-b", "--factory-startup", "--python", os.path.abspath(__file__), "--"] + sys.argv[1:]))

# ============================================================================ msh helpers
from mathutils import Matrix, Quaternion, Vector

ARGS = parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
CONT = {"HEDR", "MSH2", "MODL", "ANM2", "GEOM", "SEGM", "MATD", "ENVL"}


def walk(d, o=0, end=None, path=()):
    end = len(d) if end is None else end
    while o + 8 <= end:
        tag = d[o:o + 4].decode("latin-1")
        sz = struct.unpack_from("<I", d, o + 4)[0]
        yield path + (tag,), o, sz
        if tag in CONT:
            yield from walk(d, o + 8, o + 8 + sz, path + (tag,))
        o += 8 + sz + ((4 - sz % 4) % 4)


def crc(s):
    """ZeroEngine name hash: CRC-32 (poly 0x04C11DB7, MSB first) of the lower-case name, inverted."""
    c = 0xFFFFFFFF
    for b in s.lower().encode("latin-1", "replace"):
        c ^= b << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
    return c ^ 0xFFFFFFFF


def chunk(tag, payload):
    pad = (4 - len(payload) % 4) % 4
    return tag.encode("latin-1") + struct.pack("<I", len(payload)) + payload + b"\0" * pad


def cstr(s, align=4):
    b = s.encode("latin-1", "replace") + b"\0"
    return b + b"\0" * ((align - len(b) % align) % align)


class MshSkeleton(object):
    """MODL hierarchy of a .msh (names lower-case). rot = (x,y,z,w), pos."""

    def __init__(self, data):
        self.data = data
        self.names, self.parent, self.local, self.tran_off = [], {}, {}, {}
        cur = None
        for p, o, sz in walk(data):
            t = p[-1]
            if t == "MODL" and len(p) == 3:
                cur = {}
            elif cur is not None and len(p) == 4 and p[2] == "MODL":
                if t == "NAME":
                    cur["name"] = data[o + 8:o + 8 + sz].split(b"\0")[0].decode("latin-1").lower()
                elif t == "PRNT":
                    cur["parent"] = data[o + 8:o + 8 + sz].split(b"\0")[0].decode("latin-1").lower()
                elif t == "TRAN":
                    v = struct.unpack_from("<10f", data, o + 8)
                    n = cur.get("name")
                    if n:
                        self.names.append(n)
                        self.parent[n] = cur.get("parent", "")
                        self.local[n] = (Quaternion((v[6], v[3], v[4], v[5])), Vector(v[7:10]))
                        self.tran_off[n] = o + 8
        order, seen = [], set()

        def add(n):
            if n in seen:
                return
            pp = self.parent.get(n)
            if pp in self.local:
                add(pp)
            seen.add(n)
            order.append(n)
        for n in self.names:
            add(n)
        self.order = order

    def world(self, local=None):
        local = local or self.local
        W = {}
        for n in self.order:
            r, t = local[n]
            pp = self.parent.get(n)
            if pp in W:
                pr, pt = W[pp]
                W[n] = (pr @ r, pt + pr @ t)
            else:
                W[n] = (r.copy(), t.copy())
        return W


def chunks_of(data, path):
    """raw top-level child chunks of HEDR, by tag."""
    out = {}
    for p, o, sz in walk(data):
        if len(p) == 2 and p[0] == "HEDR":
            out.setdefault(p[1], data[o:o + 8 + sz + ((4 - sz % 4) % 4)])
    return out


def anm2(name, fps, nframes, bones):
    """bones: list of (crc, [(x,y,z)...], [(x,y,z,w)...]) one key per frame."""
    cy = struct.pack("<I", 1) + name.encode("latin-1", "replace")[:63].ljust(64, b"\0") + \
        struct.pack("<f3I", fps, 0, 0, max(0, nframes - 1))
    kf = bytearray(struct.pack("<I", len(bones)))
    for h, T, R in bones:
        kf += struct.pack("<4I", h, 0, len(T), len(R))
        for i, t in enumerate(T):
            kf += struct.pack("<I3f", i, *t)
        for i, q in enumerate(R):
            kf += struct.pack("<I4f", i, *q)
    return chunk("ANM2", chunk("CYCL", cy) + chunk("KFR3", bytes(kf)))


def patch_fram(msh2, nframes, fps):
    b = bytearray(msh2)
    for p, o, sz in walk(bytes(b)):
        if p[-1] == "FRAM":
            struct.pack_into("<2If", b, o + 8, 0, max(0, nframes - 1), fps)
    return bytes(b)


# ============================================================================ source sampling
CB = Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, 0), (0, 0, 0, 1)))   # Blender (Z up, -Y fwd) -> msh (Y up, +Z fwd, +X left)
CBi = CB.inverted()


def to_msh(M):
    return CB @ M @ CBi


def load_fbx(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=path, automatic_bone_orientation=False, ignore_leaf_bones=False)
    arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    for o in list(bpy.data.objects):
        if o.type == "MESH":
            bpy.data.objects.remove(o, do_unlink=True)
    if not arms:
        raise RuntimeError("no armature in the FBX")
    arm = max(arms, key=lambda a: len(a.data.bones))
    act = arm.animation_data.action if arm.animation_data else None
    if act is None:
        raise RuntimeError("no animation in the FBX")
    f0, f1 = [int(round(x)) for x in act.frame_range]
    sc = bpy.context.scene
    fps = sc.render.fps / (sc.render.fps_base or 1)
    names = [b.name for b in arm.data.bones]
    parent = {b.name: (b.parent.name if b.parent else "") for b in arm.data.bones}
    rest = {b.name: to_msh(arm.matrix_world @ b.matrix_local) for b in arm.data.bones}
    frames = []
    for f in range(f0, f1 + 1):
        sc.frame_set(f)
        frames.append({pb.name: to_msh(arm.matrix_world @ pb.matrix) for pb in arm.pose.bones})
    return dict(name=os.path.splitext(os.path.basename(path))[0], names=names, parent=parent, rest=rest,
                frames=frames, fps=fps)


# ============================================================================ humanoid retarget
# SWBF bone -> candidate source bones (first one present wins). TFU rigs first, then common names.
MAP = {
    "bone_root": ["hips[0]", "hips", "pelvis", "Hips", "mixamorig:Hips"],
    "bone_pelvis": ["hips[0]", "hips", "pelvis", "Hips", "mixamorig:Hips"],
    "bone_a_spine": ["spine[1]", "spine[0]", "spine", "Spine", "mixamorig:Spine"],
    "bone_b_spine": ["spine[2]", "spine1", "Spine1", "mixamorig:Spine1"],
    "bone_ribcage": ["spine[3]", "spine[2]", "chest", "spine2", "Spine2", "mixamorig:Spine2"],
    "bone_neck": ["neck[0]", "neck", "Neck", "mixamorig:Neck"],
    "bone_head": ["head[0]", "neck[2]", "head", "Head", "mixamorig:Head"],
}
for s, S in (("l", "Left"), ("r", "Right")):
    MAP.update({
        "bone_%s_clavicle" % s: ["%sShoulder[0]" % s, "%sClavicle" % s, "mixamorig:%sShoulder" % S, "%sShoulder" % S],
        "bone_%s_upperarm" % s: ["%sUpperArm[0]" % s, "%sUpperArm" % s, "mixamorig:%sArm" % S, "%sArm" % S],
        "bone_%s_forearm" % s: ["%sLowerArm[0]" % s, "%sForeArm" % s, "mixamorig:%sForeArm" % S, "%sForeArm" % S],
        "bone_%s_hand" % s: ["%sHand[0]" % s, "%sHand" % s, "mixamorig:%sHand" % S, "%sHand" % S],
        "bone_%s_thigh" % s: ["%sUpperLeg[0]" % s, "%sThigh" % s, "mixamorig:%sUpLeg" % S, "%sUpLeg" % S],
        "bone_%s_calf" % s: ["%sLowerLeg[0]" % s, "%sCalf" % s, "mixamorig:%sLeg" % S, "%sLeg" % S],
        "bone_%s_foot" % s: ["%sFoot[0]" % s, "%sFoot" % s, "mixamorig:%sFoot" % S, "%sFoot" % S],
        "bone_%s_toe" % s: ["%sFoot[1]" % s, "%sToe[0]" % s, "%sToe" % s, "mixamorig:%sToeBase" % S, "%sToeBase" % S],
    })
# direction used to match rest poses: target child joint, source child candidates
AIM = {"bone_a_spine": "bone_b_spine", "bone_b_spine": "bone_ribcage", "bone_ribcage": "bone_neck",
       "bone_neck": "bone_head"}
for s in "lr":
    AIM.update({"bone_%s_clavicle" % s: "bone_%s_upperarm" % s, "bone_%s_upperarm" % s: "bone_%s_forearm" % s,
                "bone_%s_forearm" % s: "bone_%s_hand" % s, "bone_%s_hand" % s: "eff_%s_hand" % s,
                "bone_%s_thigh" % s: "bone_%s_calf" % s, "bone_%s_calf" % s: "bone_%s_foot" % s,
                "bone_%s_foot" % s: "bone_%s_toe" % s})
HAND_TIP = ["%sMiddle[0]", "%sMetaMiddle[0]", "%sIndex[0]", "mixamorig:%sHandMiddle1"]
REQUIRED = ["bone_l_upperarm", "bone_r_upperarm", "bone_l_thigh", "bone_r_thigh", "bone_l_forearm", "bone_r_forearm"]


def resolve_map(src):
    have = set(src["names"])
    m = {}
    for t, cands in MAP.items():
        for c in cands:
            if c in have:
                m[t] = c
                break
    return m


def is_humanoid(src):
    m = resolve_map(src)
    return all(r in m for r in REQUIRED)


def arm_angle(W, up_name, lo_name):
    d = W[lo_name] - W[up_name]
    return math.degrees(math.asin(max(-1, min(1, d.y / (d.length or 1)))))


class Target(object):
    def __init__(self, basepose_path, template_path):
        self.bp = MshSkeleton(open(basepose_path, "rb").read())
        tdata = open(template_path, "rb").read()
        ch = chunks_of(tdata, ())
        self.msh2, self.skl2, self.bln2 = ch.get("MSH2"), ch.get("SKL2"), ch.get("BLN2")
        if not self.msh2:
            raise SystemExit("template %s has no MSH2 chunk" % template_path)
        self.tmpl = MshSkeleton(tdata)
        # bones to key: the SKL2 list of the template (same set as the stock animations)
        self.keyed = []
        names = {crc(n): n for n in self.bp.names}
        if self.skl2:
            n = struct.unpack_from("<I", self.skl2, 8)[0]
            for i in range(n):
                h = struct.unpack_from("<I", self.skl2, 12 + 20 * i)[0]
                if h in names:
                    self.keyed.append(names[h])
        if not self.keyed:
            self.keyed = [n for n in self.bp.order if n.startswith("bone_") or n in ("dummyroot", "hp_weapons")]

    def local_with_arm_angle(self, deg):
        """basepose local transforms with both upper arms lowered by deg (A-pose)."""
        local = dict(self.bp.local)
        if not deg:
            return local
        W = self.bp.world(local)
        for s, sign in (("l", -1), ("r", 1)):
            n = "bone_%s_upperarm" % s
            if n not in W:
                continue
            rw = Quaternion((0, 0, 1), math.radians(sign * deg)) @ W[n][0]
            pr = W[self.bp.parent[n]][0]
            local[n] = (pr.inverted() @ rw, local[n][1])
        return local


def retarget(src, tgt, pose_angle, src_angle):
    m = resolve_map(src)
    local0 = tgt.local_with_arm_angle(pose_angle)      # skeleton written to the file
    # reference: the target skeleton posed like the source rest (arms lowered by the source's
    # A-pose angle), so A-pose and T-pose output give identical motion
    TW = tgt.bp.world(tgt.local_with_arm_angle(src_angle))
    srest = {n: (M.to_quaternion(), M.translation.copy()) for n, M in src["rest"].items()}
    # rest-pose matching rotation per target bone (aligns target rest bone direction to source's)
    Qc = {}
    for t in tgt.bp.order:
        if t not in m:
            continue
        a = AIM.get(t)
        sdir = tdir = None
        if a and a in TW:
            tdir = TW[a][1] - TW[t][1]
            if a in m:
                sdir = srest[m[a]][1] - srest[m[t]][1]
            elif a.startswith("eff_") and a[4] in "lr":
                for pat in HAND_TIP:
                    c = pat % a[4]
                    if c in srest:
                        sdir = srest[c][1] - srest[m[t]][1]
                        break
        if sdir is not None and tdir is not None and sdir.length > 1e-5 and tdir.length > 1e-5:
            Qc[t] = tdir.rotation_difference(sdir)
        else:   # inherit from the nearest mapped ancestor
            p = tgt.bp.parent.get(t)
            while p and p not in Qc:
                p = tgt.bp.parent.get(p)
            Qc[t] = Qc[p].copy() if p in Qc else Quaternion()
    # hips height -> root motion scale
    sh = srest[m["bone_root"]][1].y if "bone_root" in m else 1.0
    th = TW["bone_root"][1].y if "bone_root" in TW else 1.0
    scale = (th / sh) if ARGS.scale == "auto" and sh > 1e-3 else (float(ARGS.scale) if ARGS.scale != "auto" else 1.0)
    keys = {n: ([], []) for n in tgt.keyed}
    # root motion: TFU moves the hips across the ground (lunges, dashes, steps); SWBF moves the
    # soldier itself, so travel left in bone_root makes the body drift away from the camera and
    # snap back when the clip ends. The slow part of the hip path (travel) is split off from the
    # quick part (sway, steps); --root-motion decides where the travel goes.
    P = []
    for fr in src["frames"]:
        P.append(fr[m["bone_root"]].translation * scale if "bone_root" in m and m["bone_root"] in fr else None)
    travel = [Vector() for _ in P]
    if ARGS.root_motion != "keep" and P and all(p is not None for p in P):
        n = len(P)
        w = max(1, int(round(ARGS.root_window * (ARGS.fps or src["fps"] or 30.0))))
        S = []
        for i in range(n):
            a, b = max(0, i - w // 2), min(n, i + w // 2 + 1)
            S.append(sum((P[j] for j in range(a, b)), Vector()) / (b - a))
        for i in range(n):
            d = S[i] - S[0]
            travel[i] = Vector((d.x, 0.0, d.z))
        if ARGS.root_motion == "lock":            # no horizontal hip movement at all
            travel = [Vector((p.x - P[0].x, 0.0, p.z - P[0].z)) for p in P]
    for fi, fr in enumerate(src["frames"]):
        Wrot = {}
        for t, s in m.items():
            if s not in fr:
                continue
            q = fr[s].to_quaternion()
            delta = q @ srest[s][0].inverted()
            Wrot[t] = delta @ Qc[t] @ TW[t][0]
        root_pos = P[fi]
        if root_pos is not None and ARGS.root_motion in ("inplace", "lock"):
            root_pos = root_pos - travel[fi]
        # FK over the target hierarchy: helpers keep their basepose transforms
        W = {}
        loc = {}
        for n in tgt.bp.order:
            r, t = local0[n]
            pp = tgt.bp.parent.get(n)
            pr, pt = W[pp] if pp in W else (Quaternion(), Vector())
            if n in Wrot:
                r = pr.inverted() @ Wrot[n]
            if n == "dummyroot" and ARGS.root_motion == "dummyroot":
                t = travel[fi].copy()           # like the stock run cycles: travel on dummyroot
            if n == "bone_root" and root_pos is not None:
                t = pr.inverted() @ (root_pos - pt)
            loc[n] = (r, t)
            W[n] = (pr @ r, pt + pr @ t)
        for n in tgt.keyed:
            r, t = loc[n]
            T, R = keys[n]
            if R and (R[-1][0] * r.x + R[-1][1] * r.y + R[-1][2] * r.z + R[-1][3] * r.w) < 0:
                r = -r
            R.append((r.x, r.y, r.z, r.w))
            T.append((t.x, t.y, t.z))
    return keys, scale, m


def write_humanoid(src, tgt, out_path, pose_angle, src_angle):
    keys, scale, m = retarget(src, tgt, pose_angle, src_angle)
    nf = len(src["frames"])
    fps = ARGS.fps or src["fps"] or 30.0
    msh2 = bytearray(patch_fram(tgt.msh2, nf, fps))
    # frame 0 also in the MODL transforms (like the stock files)
    t2 = MshSkeleton(chunk("HEDR", bytes(msh2)))
    for n, off in t2.tran_off.items():
        if n in keys and keys[n][1]:
            rel = off - 8  # offsets were taken inside the HEDR wrapper
            struct.pack_into("<4f", msh2, rel + 12, *keys[n][1][0])
            struct.pack_into("<3f", msh2, rel + 28, *keys[n][0][0])
    bones = [(crc(n), keys[n][0], keys[n][1]) for n in tgt.keyed]
    body = bytes(msh2) + (tgt.skl2 or b"") + (tgt.bln2 or b"") + anm2("fullanimation", fps, nf, bones) + chunk("CL1L", b"")
    open(out_path, "wb").write(chunk("HEDR", body))
    return "humanoid", nf, scale


# ============================================================================ native skeleton
def safe(n):
    return re.sub(r"[^A-Za-z0-9_]", "_", n).strip("_") or "bone"


def write_native(src, out_path):
    names = src["names"]
    sn = {}
    used = set()
    for n in names:
        s = safe(n)
        while s.lower() in used:
            s += "_"
        used.add(s.lower())
        sn[n] = s
    rest = src["rest"]
    nf = len(src["frames"])
    fps = ARGS.fps or src["fps"] or 30.0

    models = bytearray()
    for i, n in enumerate(names):
        p = src["parent"].get(n)
        L = rest[n] if not p else rest[p].inverted() @ rest[n]
        l, q, s = L.decompose()
        body = chunk("MTYP", struct.pack("<I", 0)) + chunk("MNDX", struct.pack("<I", i + 1)) + \
            chunk("NAME", cstr(sn[n])) + (chunk("PRNT", cstr(sn[p])) if p else b"") + \
            chunk("FLGS", struct.pack("<I", 0)) + \
            chunk("TRAN", struct.pack("<10f", 1, 1, 1, q.x, q.y, q.z, q.w, l.x, l.y, l.z))
        models += chunk("MODL", body)
    bb = struct.pack("<10f", 0, 0, 0, 1, 0, 0, 0, 1, 1, 1)
    sinf = chunk("SINF", chunk("NAME", cstr(src["name"][:60])) + chunk("FRAM", struct.pack("<2If", 0, max(0, nf - 1), fps)) +
                 chunk("BBOX", bb + struct.pack("<f", 1)))
    msh2 = chunk("MSH2", sinf + chunk("MATL", struct.pack("<I", 0)) + bytes(models))
    keys = []
    prevq = {}
    for n in names:
        T, R = [], []
        p = src["parent"].get(n)
        for fr in src["frames"]:
            M = fr[n] if not p else fr[p].inverted() @ fr[n]
            l, q, s = M.decompose()
            if n in prevq and prevq[n].dot(q) < 0:
                q = -q
            prevq[n] = q
            if ARGS.in_place and not p:
                l = Vector((0.0, l.y, 0.0))
            T.append((l.x, l.y, l.z))
            R.append((q.x, q.y, q.z, q.w))
        keys.append((crc(sn[n]), T, R))
    skl2 = struct.pack("<I", len(names)) + b"".join(struct.pack("<2I3f", crc(sn[n]), 0, 1.0, 0, 0) for n in names)
    bln2 = struct.pack("<I", len(names)) + b"".join(struct.pack("<2I", crc(sn[n]), 0) for n in names)
    body = msh2 + chunk("SKL2", skl2) + chunk("BLN2", bln2) + anm2("fullanimation", fps, nf, keys) + chunk("CL1L", b"")
    open(out_path, "wb").write(chunk("HEDR", body))
    return "native", nf, 1.0


# ============================================================================ main
def write_basepose(tgt, out_dir, angle, label):
    """basepose.msh for the bank: the stock basepose with the chosen arm pose."""
    d = bytearray(tgt.bp.data)
    local = tgt.local_with_arm_angle(angle)
    for n, off in tgt.bp.tran_off.items():
        r, t = local[n]
        struct.pack_into("<4f", d, off + 12, r.x, r.y, r.z, r.w)
    path = os.path.join(out_dir, "basepose.msh" if label == "tpose" else "basepose_apose.msh")
    open(path, "wb").write(bytes(d))
    return path


def main():
    t0 = time.time()
    os.makedirs(ARGS.out, exist_ok=True)
    files = [ARGS.inp] if os.path.isfile(ARGS.inp) else sorted(glob.glob(os.path.join(ARGS.inp, "**", "*.fbx"), recursive=True))
    if ARGS.filter:
        files = [f for f in files if ARGS.filter.lower() in os.path.basename(f).lower()]
    pi, pn = (int(x) for x in ARGS.part.split("/"))
    files = files[pi - 1::pn]
    tgt = None
    if ARGS.mode != "native":
        if not os.path.exists(ARGS.basepose):
            sys.exit("basepose not found: %s (pass --basepose)" % ARGS.basepose)
        tpl = ARGS.template
        if not tpl:
            cands = sorted(f for f in glob.glob(os.path.join(os.path.dirname(ARGS.basepose), "*.msh"))
                           if os.path.basename(f).lower() != "basepose.msh")
            if not cands:
                sys.exit("no animation .msh next to the basepose to use as template (pass --template)")
            tpl = cands[0]
        tgt = Target(ARGS.basepose, tpl)
        print("target skeleton: %s (%d keyed bones), template %s" % (ARGS.basepose, len(tgt.keyed), os.path.basename(tpl)))
    rep_path = os.path.join(ARGS.out, "_report.tsv")
    new = not os.path.exists(rep_path)
    rep = open(rep_path, "a", encoding="utf-8")
    if new:
        rep.write("animation\tstatus\tmode\tframes\tsource_rest_pose\toutput_pose\troot_scale\tnote\n")
    pose_written = set()
    done = fail = skip = 0
    for i, f in enumerate(files):
        stem = os.path.splitext(os.path.basename(f))[0]
        out = os.path.join(ARGS.out, stem.lower() + ".msh")
        if os.path.exists(out) and not ARGS.overwrite:
            skip += 1
            continue
        try:
            src = load_fbx(f)
            human = is_humanoid(src) if ARGS.mode == "auto" else ARGS.mode == "humanoid"
            src_pose = "-"
            if human:
                m = resolve_map(src)
                W = {n: M.translation for n, M in src["rest"].items()}
                ang = -arm_angle(W, m["bone_l_upperarm"], m["bone_l_forearm"])
                src_pose = ARGS.source_pose if ARGS.source_pose != "auto" else ("tpose" if ang < 20 else "apose")
                # arm angle of the source rest pose used to line the skeletons up
                sa = 0.0 if src_pose == "tpose" else (ang if ang > 10 else 45.0)
                src_pose += " (%.0f deg)" % ang
                pa = 0.0
                if ARGS.pose == "apose":
                    pa = ARGS.apose_angle if ARGS.apose_angle is not None else (ang if ang > 10 else 45.0)
                kind, nf, sc = write_humanoid(src, tgt, out, pa, sa)
                key = (ARGS.pose, round(pa))
                if key not in pose_written:
                    pose_written.add(key)
                    write_basepose(tgt, ARGS.out, pa, ARGS.pose)
                outpose = ARGS.pose + ("" if ARGS.pose == "tpose" else " (%.0f deg)" % pa)
            else:
                kind, nf, sc = write_native(src, out)
                outpose = "own skeleton"
            rep.write("%s\tok\t%s\t%d\t%s\t%s\t%.3f\t\n" % (stem, kind, nf, src_pose, outpose, sc))
            done += 1
            print("[%d/%d] %s -> %s (%s, %d frames)" % (i + 1, len(files), stem, os.path.basename(out), kind, nf), flush=True)
        except Exception as e:
            fail += 1
            rep.write("%s\terror\t\t\t\t\t\t%s\n" % (stem, str(e).replace("\t", " ").replace("\n", " ")))
            print("[%d/%d] %s FAILED: %s" % (i + 1, len(files), stem, e), flush=True)
            traceback.print_exc()
        rep.flush()
        if ARGS.limit and done >= ARGS.limit:
            break
    rep.close()
    print("converted %d, skipped %d (exist), failed %d in %.1f min -> %s" % (done, skip, fail, (time.time() - t0) / 60, ARGS.out))


main()
