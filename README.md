# STBG_Render

A Blender add-on for product renders. It handles the whole job from an empty scene to named, cropped image files, in one sidebar tab (**3D Viewport › N › STBG_Render**):

| Tab | What it does |
|---|---|
| **Render** | Imports models onto their paired empties and reuses the scene's materials. Reads the finish, saves `[Set_]{model}_Szene.blend` and renders with automatic file names. |
| **Material** | Rotates UVs by 90° and animates the finish (Material Pass Index) per frame range. |
| **Schlauch** | Builds the shower hose (parabola tube) between the empties `S_01` and `S_02`. |
| **Batch** | Renders a list of saved scene files in background Blender processes. |
| **Global Parameters** | Sets 4550 × 4550 px, PNG 16 bit, 15 % compression, 300 ppi, ACES 2.0 / Look None and green camera safe areas. These are applied every time the scene is saved. |
| **Export** | Writes every render into preset folders: `Original` (PNG) plus centre crops as 300 ppi JPGs. The crops are `Steinberg` 3550², `2500x2500 Reuter` 2500² (`_st` → `_m`) and `2665x3550 Hochkante`. |

## Install

Download the zip for your Blender from [`dist/`](dist). Install **one** of them:

| File | Blender | How |
|---|---|---|
| `stbg_render-<version>-legacy.zip` | 4.0 and newer | *Preferences › Add-ons › Install from Disk*, then tick the add-on |
| `stbg_render-<version>-extension.zip` | 4.2 and newer | Drag and drop the zip onto the Blender window |

Before installing, turn off the stand-alone *Render Automation* and *Parabola Tube Generator* add-ons. Restart Blender after an update.

## Guide

The step-by-step guide with screenshots is in [`docs/STBG_Render_1.4_Guide.pdf`](docs/STBG_Render_1.4_Guide.pdf).

## Build

```
python build.py
```

This writes both zips to `dist/` from the `stbg_render/` source folder.
