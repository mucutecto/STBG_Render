# STBG_Render

A Blender add-on for product renders. It handles the whole job from an empty scene to named, cropped image files, in one sidebar tab (**3D Viewport › N › STBG_Render**):

| Tab | What it does |
|---|---|
| **Render** | Imports models onto their paired empties and reuses the scene's materials. Reads the finish, saves `[Set_]{model}_Szene.blend` and renders with automatic file names. |
| **Material** | Rotates UVs by 90° and animates the finish (Material Pass Index) per frame range. |
| **Schlauch** | Builds the shower hose (parabola tube) between the empties `S_01` and `S_02`. |
| **Batch** | Renders a list of saved scene files in background Blender processes. |
| **GMRep** | Replaces materials in many `.blend` files at once with materials from a library file. Materials with the same name in several files are one row; each file gets a backup in `_gmrep_backup`, is changed in a background Blender and saved. |
| **Global Parameters** | Sets 4550 × 4550 px, PNG 16 bit, 15 % compression, 300 ppi, ACES 2.0 / Look None and green camera safe areas. These are applied every time the scene is saved. |
| **Export** | Writes every render into preset folders: `Original` (PNG) plus centre crops as 300 ppi JPGs. The crops are `Steinberg` 3550², `2500x2500 Reuter` 2500² (`_st` → `_m`) and `2665x3550 Hochkante`. |

The **STBG_Render Settings** switch above the tabs (new in 1.5.1) decides who sets up Blender:

- **On** (default): the Global Parameters are written into the open scene and applied on every Save Scene As, the safe-area lines are green, and Ctrl+F12 / Render Animation save the frames with the automatic names.
- **Off**: the same settings of the open scene go back to the values of a new Blender scene (1920 × 1080, PNG 8 bit, AgX, 72 ppi, standard safe areas, hidden in the camera, black lines). Ctrl+F12 is Blender's own again and Save Scene As no longer changes the scene. The tools in the tabs still work when you use them.

The **Reset** button at the end of the Global / Export row puts the settings you change in the sidebar back to their defaults: source and import options, batch list, export presets, global parameters and the settings switch. The settings in *Preferences › Add-ons › STBG_Render* (finish mapping, empty pairs, file names, folders) are kept; their own ↺ buttons restore the default tables. It asks first; an option also clears the add-on data of the open scene, including the GMRep lists. Objects, materials and keyframes are never touched.

## Install

Download the zip for your Blender from the [latest release](https://github.com/mucutecto/STBG_Render/releases/latest) (also in [`dist/`](dist)). Install **one** of them:

| File | Blender | How |
|---|---|---|
| `stbg_render-<version>-legacy.zip` | 4.0 and newer | *Preferences › Add-ons › Install from Disk*, then tick the add-on |
| `stbg_render-<version>-extension.zip` | 4.2 and newer | Drag and drop the zip onto the Blender window |

Before installing, turn off the stand-alone *Render Automation* and *Parabola Tube Generator* add-ons. The stand-alone *GMRep* may stay on, but it is no longer needed. Restart Blender after an update.

### Settings in the add-on preferences (1.6)

*Preferences › Add-ons › STBG_Render* holds the settings that are the same in every file. Edit them there; with Auto-Save Preferences on they are stored at once, otherwise press **Save Preferences**. The ⚙ buttons in the Render tab open this page.

- **Finish Mapping**: material index › finish › file name suffix. **Add Finish** adds a row with the next index; type its name and suffix. The list has no limit.
- **Empty Pairs**: `_B` › `_T`
- **File Names**: prefix, suffix, overwrite, automatic names for Ctrl+F12
- **Folders**: scenes, models, renders and saved scenes

The default finish table since 1.6:

| Index | Finish | Suffix |
|---|---|---|
| 0 | Chrom | *(none)* |
| 1 | Rose Gold | `_RG` |
| 2 | Mattblack | `_S` |
| 3 | Dark Bronze | `_DB` |
| 4 | Brushed Nickel | `_BN` |
| 5 | Brushed Gold | `_BG` |
| 6 | Brushed Copper | `_BC` |
| 7 | Brushed Warm Bronze | `_BWB` |
| 8 | Brushed Gun Metal | `_BGM` |
| 9 | Brushed Steel | `_BS` |

When you update, a finish table that still has an old default order is replaced by this one. A table you changed yourself is kept, and its rows get the finish names.

## Presentation

How the add-on works, tab by tab, and what changed in each version: [`docs/STBG_Render_1.5.0.pdf`](docs/STBG_Render_1.5.0.pdf).

## Build

```
python build.py
```

This writes both zips to `dist/` from the `stbg_render/` source folder.
