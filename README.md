# STBG_Render

A Blender add-on for product renders. It handles the whole job from an empty scene to named, cropped image files, in one sidebar tab (**3D Viewport › N › STBG_Render**). Since 1.7 its three tabs follow the order of the work: prepare each scene in its own file, then render them all from an empty file.

**Prepare** (in the scene file, top to bottom; every step shows its value and a ✓ when done):

| Step | What it does |
|---|---|
| **01 Scene** | Opens the base scene, or works in the open one. |
| **02 Import** | Imports models onto their paired empties and reuses the scene's materials. |
| **03 Materials** | Replaces materials of the open file with materials from a library file (Auto-Match also maps `Name.001` to `Name`). Ctrl+Z undoes it. |
| **04 Finish** | Shows the finish of the current frame, animates the Material Pass Index per frame range and rotates UVs by 90°. |
| **05 Cameras** | Chooses which imported model each camera renders. Optional **set name** per camera: for a camera that shows several products, it replaces the model name in the file name (the finish still comes from the chosen model; characters Windows does not allow in file names are removed). The number after `_st` counts the cameras of each file name: the first camera gives `st1`, the next camera with the same name `st2`. **Camera Fit** (new in 1.8): every camera moves (same angle, pointing at the model's `_B` null) until the model covers 80 % of the Center-Cut Title Safe area (margins 0.44 / 0.44 of Global Parameters); Shift X/Y centres the model, and the sensor changes only when the camera cannot move (Clip Start, Clip End, or scene geometry behind it that would come into view). With one imported model all cameras are fitted on import; with several, a camera is fitted when its model is chosen. Moving, turning or scaling the null refits its cameras (1.8.1) once it stands still; a restored camera no longer follows. *Fit All*, *Fit Active* and *Restore Cameras* are in the panel; the automatic fit follows the settings switch. |
| **06 Hose** | Builds the shower hose (parabola tube) between the empties `S_01` and `S_02` and gives it `Steinberg_Flat` (any material of the scene can be picked; without it `Parabola_Default` is used). |
| **07 Output** | The folder of the renders and the next file name. |
| **08 Save** | Saves `[Set_]{model}_Szene.blend`. **Save & Close** saves, then opens an empty file and shows Batch. |
| Test Render | Renders the current frame or the frame range with the automatic names. |

**Create** (new in 1.9): scene files in batches from one base scene, each made in a background Blender (the base scene is never changed; you can keep working).

| Part | What it does |
|---|---|
| **Mode** | *One Model per Scene*: every model file of a folder becomes `{model}_Szene.blend`, every camera fitted to it (each keeps its Camera Fit mode of the base scene). *Groups of Models*: every group of two or more models becomes `Set_{name}_Szene.blend`. |
| **01 Base Scene** | The base scene file. Its cameras and collections are read in the background as soon as it is chosen; pick the collection that receives the models. |
| **02 Models** / **02 Groups** | A models folder (pattern, Scan Folder), or the list of groups: set name, model files and, per camera, *Group* (frames all models together) or one model (aimed at its null), and *Fit*, *Width* (only the width fills the Center-Cut) or *Not Moved*. The chosen model gives the camera's file name and finish; group cameras get the set name. Add as many groups as you need. |
| **03 Save** | The save folder of 08 Save, *Overwrite Existing Scenes* (off: existing files are skipped) and *Add to Batch*. |

The cameras' choices (Group, Fit / Width / Not Moved) are kept in the scene: Prepare › 05 Cameras › Camera Fit shows and changes them, and moving a null refits the cameras that frame it.

**Batch** (in an empty file):

| Step | What it does |
|---|---|
| **01 Scenes** | The list of saved scene files (folder or single files). |
| **02 Images** | Writes every render into preset folders: `Original` (PNG) plus centre crops as JPGs. The crops are `Steinberg` 3550², `2500x2500 Reuter` 2500² (`_st` → `_m`) and `2665x3550 Hochkante`. |
| **03 Frames** | Frame range or current frame, and what happens with files without a model. |
| **04 Materials in files** | GMRep: replaces materials in many `.blend` files at once. Materials with the same name in several files are one row; each file gets a backup in `_gmrep_backup`, is changed in a background Blender and saved. |
| **Render N Scenes** | Renders the list in background Blender processes. While it runs the tab shows the progress (new in 1.7.3): total bar, current file and frame, samples, elapsed time, remaining time, finish time and time per frame. |

**Settings**: Global Parameters (4550 × 4550 px, PNG 16 bit, 15 % compression, 300 ppi, ACES 2.0 / Look None and green camera safe areas, applied every time the scene is saved), the add-on preferences and Reset.

The **STBG_Render Settings** switch above the tabs (new in 1.5.1) decides who sets up Blender:

- **On** (default): the Global Parameters are written into the open scene and applied on every Save Scene As, the safe-area lines are green, and Ctrl+F12 / Render Animation save the frames with the automatic names.
- **Off**: the same settings of the open scene go back to the values of a new Blender scene (1920 × 1080, PNG 8 bit, AgX, 72 ppi, standard safe areas, hidden in the camera, black lines). Ctrl+F12 is Blender's own again and Save Scene As no longer changes the scene. The tools in the tabs still work when you use them.

The **Reset** button (↺ at the end of the tab row) puts the settings you change in the sidebar back to their defaults: source and import options, batch list, export presets, global parameters and the settings switch. The settings in *Preferences › Add-ons › STBG_Render* (finish mapping, empty pairs, file names, folders) are kept; their own ↺ buttons restore the default tables. It asks first; an option also clears the add-on data of the open scene, including the GMRep lists. Objects, materials and keyframes are never touched.

## Install

Download the zip for your Blender from the [latest release](https://github.com/mucutecto/STBG_Render/releases/latest) (also in [`dist/`](dist)). Install **one** of them:

| File | Blender | How |
|---|---|---|
| `stbg-<version>-legacy.zip` | 4.0 and newer | *Preferences › Add-ons › Install from Disk*, then tick the add-on |
| `stbg-<version>-extension.zip` | 4.2 and newer | Drag and drop the zip onto the Blender window |

Since 1.8.1 the add-on installs as **STBG** (id `stbg`), separate from the original *STBG_Render* (id `stbg_render`): both can be installed, but only one can be on at a time, and STBG starts with its own preferences (folders, tables). When it is turned on, STBG turns off the add-ons it replaces (the original *STBG_Render* and the stand-alone *Render Automation*, *Parabola Tube Generator* and *Render Tube Suite*) and says so in the status line (1.8.2). The stand-alone *GMRep* may stay on, but it is no longer needed. Restart Blender after an update.

### Settings in the add-on preferences (1.6)

*Preferences › Add-ons › STBG_Render* holds the settings that are the same in every file. Edit them there; with Auto-Save Preferences on they are stored at once, otherwise press **Save Preferences**. The ⚙ buttons in Prepare and Settings › Open Preferences open this page.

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
