# TFU PC Animations to SWBF2 MSH

Python scripts that convert animations from **Star Wars: The Force Unleashed (PC)** to FBX, and then to animation `.msh` files for **Star Wars Battlefront II (2005)**.

```
.animations + .gto  -->  .fbx  -->  .msh
```

| File | What it does |
| --- | --- |
| `tfu_anims_to_fbx.py` | Converts `.animations` files to FBX. Finds the matching `.gto` skeleton for each animation and exports it with the skinned mesh at 30 fps. |
| `fbx_to_swbf_msh.py` | Converts FBX animations to SWBF2 `.msh`. Humanoids are retargeted onto the stock soldier skeleton; everything else keeps its own skeleton. |
| `fmt_swtfu_pc.py` | Noesis plugin for the game's files. `tfu_anims_to_fbx.py` uses its decoders, so keep the two files in the same folder. |

## Requirements

- [Blender](https://www.blender.org/) 3.6 or newer
- Python 3, to start the scripts. They then run themselves inside Blender.
- Your own extracted TFU (PC) `.animations` and `.gto` files. No game files are included here.
- The SWBF2 ModTools, for the stock soldier `basepose.msh`

Noesis is not needed for the conversion.

On Windows, Blender is found automatically in its usual install folders. If it isn't found, add `--blender "C:\path\to\blender.exe"`.

## Setup

Download the repo (**Code > Download ZIP**) and extract it, keeping all three scripts in one folder. Open a command prompt in that folder.

## Step 1: TFU animations to FBX

```
python tfu_anims_to_fbx.py --anims "D:\TFU\Animations" --models "D:\TFU\Models" --out "D:\TFU\FBX"
```

Both input folders are searched including subfolders. To try a few files first:

```
python tfu_anims_to_fbx.py --anims "D:\TFU\Animations" --models "D:\TFU\Models" --out "D:\TFU\FBX" --filter felWar --limit 3
```

| Option | Meaning |
| --- | --- |
| `--anims DIR` | Folder with `.animations` files (required) |
| `--models DIR` | Folder with `.gto` models (required) |
| `--out DIR` | Output folder (default: `FBX` inside the animations folder) |
| `--no-mesh` | Skeleton and animation only; faster, smaller files |
| `--filter TEXT` | Only animations whose file name contains the text |
| `--model NAME` | Use one `.gto` for every animation, e.g. `mb_felucianWarrior.gto` |
| `--limit N` | Stop after N conversions |
| `--part I/N` | Split the work between N copies running at once, e.g. `1/4`, `2/4` |
| `--overwrite` | Convert again even if the output exists |
| `--rotation-mode native\|dll_inverse` | Rotation convention (default `native`) |
| `--plugin FILE` | Path to `fmt_swtfu_pc.py` if it is somewhere else |

The FBX meshes have UVs and skin weights, but no materials or textures.

## Step 2: FBX to SWBF2 MSH

```
python fbx_to_swbf_msh.py --in "D:\TFU\FBX" --out "D:\TFU\MSH"
```

`--in` can be a folder or a single `.fbx`. The script reads the stock skeleton from:

```
C:\BF2_ModTools\assets\Animations\SoldierAnimationBank\human_0\basepose.msh
```

If your ModTools are elsewhere, pass that file with `--basepose`. Another animation `.msh` must be next to it to act as a template, or be given with `--template`.

| Option | Meaning |
| --- | --- |
| `--in PATH` | FBX file or folder (required) |
| `--out DIR` | Output folder |
| `--mode auto\|humanoid\|native` | Pick the output type automatically (default) or force one |
| `--pose tpose\|apose` | Arm pose of the output skeleton (default `tpose`, like the stock soldier) |
| `--apose-angle DEG` | Arm angle below horizontal for `--pose apose` |
| `--source-pose auto\|apose\|tpose` | Rest pose of the FBX, if it is detected wrongly |
| `--root-motion MODE` | How humanoid travel is handled, see below |
| `--root-window SEC` | How slow a hip movement counts as travel (default 0.5) |
| `--in-place` | Native mode: remove the root bone's horizontal travel |
| `--scale auto\|N` | Root motion scale |
| `--fps N` | Output frame rate (default: same as the FBX) |
| `--filter`, `--limit`, `--part`, `--overwrite`, `--blender` | Same as step 1 |

`--root-motion` modes:

- `inplace` (default): removes travel across the ground, keeps steps and body sway
- `lock`: the hips never move horizontally
- `dummyroot`: moves the travel onto `dummyroot`, like the stock run and walk cycles
- `keep`: leaves the hip motion as it is in the FBX

### T-pose or A-pose?

Use the default `tpose` for models rigged to the stock SWBF2 soldier. Use `--pose apose` for models you rigged in an A-pose, such as ported TFU characters.

For humanoids, a matching skeleton is written next to the animations: `basepose.msh` for T-pose or `basepose_apose.msh` for A-pose.

### Vehicles, creatures and props

These are written with their own skeleton, so the animation plays on a model rigged with the same bone names. Characters other than letters, numbers and `_` in bone names become `_`.

## Using the files in SWBF2

The `.msh` files are animation sources for ZenAsset or `munge_animation`. Put the humanoid ones in a `SoldierAnimationBank` folder together with their basepose, then munge.

## Troubleshooting

Both scripts write a `_report.tsv` in the output folder with the result and any error for each file.

- **`Blender not found`**: pass `--blender` with the full path to `blender.exe`.
- **`no_model` in the report**: no `.gto` in `--models` matches that animation's bones. Add more models or force one with `--model`.
- **`basepose not found`**: pass `--basepose`. This is also needed for non-humanoid files unless you add `--mode native`.
- **Files are skipped**: existing outputs are kept so you can resume. Use `--overwrite` to redo them.

## Disclaimer

This is an unofficial fan project, not affiliated with or endorsed by Lucasfilm, Disney or the games' developers and publishers.
