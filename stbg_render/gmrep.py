# SPDX-License-Identifier: GPL-3.0-or-later
"""GMRep tab - Global Material Replacer (from the stand-alone GMRep 1.0.0).

Scan several .blend files, build one condensed list of their materials
(materials whose names match 100% are merged into a single entry) and
replace them globally with materials taken from a library .blend file. Each
file is changed and saved by its own background Blender process.

Settings live in the scene (Scene.stbg_gmrep); operators are
stbg_render.gmrep_*, so the stand-alone GMRep can stay enabled.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import (
    Menu,
    Operator,
    OperatorFileListElement,
    Panel,
    PropertyGroup,
    UIList,
)

from .common import SidebarPanel, redraw

BACKUP_DIR_NAME = "_gmrep_backup"
RESULT_TAG = "GMREP_RESULT:"
LOG_TEXT_NAME = "GMRep_Log.txt"
REPORT_TEXT_NAME = "GMRep_Report.txt"


# -----------------------------------------------------------------------------
# Background worker (runs inside a separate Blender process, one per file)
# -----------------------------------------------------------------------------

WORKER_SCRIPT = r'''
import bpy, sys, json, traceback

RESULT_TAG = "GMREP_RESULT:"

def run(job):
    result = {"replaced": [], "missing_in_library": [], "not_found": [],
              "saved": False, "error": ""}
    library = job["library"]
    mapping = job["mapping"]

    local = {m.name: m for m in bpy.data.materials if m.library is None}
    todo = {old: new for old, new in mapping.items() if old in local}
    result["not_found"] = sorted(set(mapping) - set(todo))

    wanted = sorted(set(todo.values()))
    names = []
    loaded_ids = []
    if wanted:
        with bpy.data.libraries.load(library, link=job["link"],
                                     relative=job["link"]) as (data_from, data_to):
            available = set(data_from.materials)
            names = [n for n in wanted if n in available]
            data_to.materials = list(names)
        loaded_ids = list(data_to.materials)

    loaded = {n: m for n, m in zip(names, loaded_ids) if m is not None}
    result["missing_in_library"] = sorted(set(wanted) - set(loaded))

    replaced_old = []
    for old_name, new_name in sorted(todo.items()):
        new_mat = loaded.get(new_name)
        if new_mat is None:
            continue
        old_mat = local[old_name]
        if old_mat == new_mat:
            continue
        old_mat.user_remap(new_mat)
        replaced_old.append(old_mat)
        result["replaced"].append([old_name, new_name])

    # Delete the replaced materials from the file (even if they had a fake user).
    removed = 0
    for old_mat in replaced_old:
        try:
            old_mat.use_fake_user = False
            bpy.data.materials.remove(old_mat, do_unlink=True)
            removed += 1
        except Exception:
            pass
    result["removed"] = removed

    # Appended copies get a ".001" suffix when the name already existed.
    # Give them back the exact library name if it is free now.
    if job["keep_name"] and not job["link"]:
        local_names = {m.name for m in bpy.data.materials if m.library is None}
        for new_name, mat in loaded.items():
            if mat.name != new_name and new_name not in local_names:
                mat.name = new_name
                local_names.add(new_name)

    # Purge orphan data left behind by the deleted materials
    # (node groups, images, textures...), recursively.
    result["purged"] = 0
    if result["replaced"]:
        try:
            result["purged"] = int(bpy.data.orphans_purge(
                do_local_ids=True, do_linked_ids=True, do_recursive=True) or 0)
        except TypeError:  # very old API without keywords
            for _ in range(10):
                n = bpy.data.orphans_purge()
                if not n:
                    break
                result["purged"] += n
        # Old names that still exist locally (and are not a library name) = not deleted.
        local_now = {m.name for m in bpy.data.materials if m.library is None}
        result["leftover"] = sorted(old for old, _new in result["replaced"]
                                    if old in local_now and old not in loaded)

    if result["replaced"]:
        bpy.ops.wm.save_mainfile(filepath=bpy.data.filepath)
        result["saved"] = True
    return result


def main():
    argv = sys.argv
    job_path = argv[argv.index("--") + 1]
    with open(job_path, "r", encoding="utf-8") as fh:
        job = json.load(fh)
    try:
        result = run(job)
    except Exception as exc:
        traceback.print_exc()
        result = {"replaced": [], "missing_in_library": [], "not_found": [],
                  "saved": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    print(RESULT_TAG + json.dumps(result))
    sys.stdout.flush()

main()
'''


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def norm_path(path):
    """Absolute, case-normalised path used to compare files."""
    return os.path.normcase(os.path.normpath(os.path.abspath(bpy.path.abspath(path))))


def get_settings(context):
    return context.scene.stbg_gmrep


def get_runtime(context):
    return context.window_manager.stbg_gmrep_runtime


def gmrep_running(context=None):
    """True while files are being replaced (used by the Reset button)."""
    runtime = getattr((context or bpy.context).window_manager, "stbg_gmrep_runtime", None)
    return bool(runtime and runtime.is_running)


def read_material_names(filepath):
    """Return the names of the local materials stored in a .blend file."""
    with bpy.data.libraries.load(filepath, link=False) as (data_from, _data_to):
        names = list(data_from.materials)
    return names


def find_file_item(settings, filepath):
    key = norm_path(filepath)
    for item in settings.files:
        if norm_path(item.filepath) == key:
            return item
    return None


def add_target_file(settings, filepath):
    """Add a .blend to the target list. Returns True if it was added."""
    filepath = os.path.abspath(bpy.path.abspath(filepath))
    if not filepath.lower().endswith(".blend"):
        return False
    if find_file_item(settings, filepath) is not None:
        return False
    item = settings.files.add()
    item.name = os.path.basename(filepath)
    item.filepath = filepath
    settings.files_index = len(settings.files) - 1
    return True


def scan_targets(settings):
    """Read every enabled target file and rebuild the condensed material list.

    Materials whose names match exactly (case-sensitive, 100%) are merged into a
    single entry that remembers every file it was found in. Existing replacement
    choices are kept for names that are still present.
    """
    previous = {m.name: m.replacement for m in settings.materials}
    previous_active = ""
    if 0 <= settings.materials_index < len(settings.materials):
        previous_active = settings.materials[settings.materials_index].name

    condensed = {}
    scanned = errors = 0
    for item in settings.files:
        if not item.enabled:
            continue
        path = bpy.path.abspath(item.filepath)
        if not os.path.isfile(path):
            item.status = 'ERROR'
            item.message = "File not found"
            item.material_count = -1
            errors += 1
            continue
        try:
            names = read_material_names(path)
        except Exception as exc:  # corrupt / unreadable / newer version
            item.status = 'ERROR'
            item.message = "Cannot read file: %s" % exc
            item.material_count = -1
            errors += 1
            continue
        item.status = 'SCANNED'
        item.message = "%d material(s)" % len(names)
        item.material_count = len(names)
        scanned += 1
        for name in names:
            condensed.setdefault(name, []).append(path)

    settings.materials.clear()
    new_active = 0
    for i, name in enumerate(sorted(condensed, key=lambda n: (n.lower(), n))):
        mat = settings.materials.add()
        mat.name = name
        mat.replacement = previous.get(name, "")
        for path in condensed[name]:
            src = mat.sources.add()
            src.name = path
        if name == previous_active:
            new_active = i
    settings.materials_index = new_active
    return scanned, errors, len(condensed)


def load_library(settings):
    """Read the material names of the library file. Returns (ok, message)."""
    settings.library_materials.clear()
    path = bpy.path.abspath(settings.library_path)
    if not path:
        return False, "No library file set"
    if not os.path.isfile(path):
        return False, "Library file not found: %s" % path
    try:
        names = read_material_names(path)
    except Exception as exc:
        return False, "Cannot read library: %s" % exc
    for name in sorted(names, key=lambda n: (n.lower(), n)):
        settings.library_materials.add().name = name
    return True, "Library loaded: %d material(s)" % len(names)


def collect_mapping_per_file(settings):
    """{normalised file path: {old material: library material}}"""
    per_file = {}
    for mat in settings.materials:
        if not mat.replacement:
            continue
        for src in mat.sources:
            per_file.setdefault(norm_path(src.name), {})[mat.name] = mat.replacement
    return per_file


def mapped_count(settings):
    return sum(1 for m in settings.materials if m.replacement)


def scan_local(settings):
    """Fill the list with the materials used in the open file (replacements
    chosen before are kept). Returns the number of materials."""
    previous = {m.name: m.replacement for m in settings.local_materials}
    settings.local_materials.clear()
    names = sorted((m.name for m in bpy.data.materials
                    if m.library is None and m.users > 0),
                   key=lambda n: (n.lower(), n))
    for name in names:
        item = settings.local_materials.add()
        item.name = name
        item.replacement = previous.get(name, "")
    settings.local_index = min(settings.local_index, max(0, len(names) - 1))
    return len(names)


def replace_local(settings):
    """Replace the mapped materials of the open file with library materials
    (same steps as the background worker, without saving or purging)."""
    result = {"replaced": [], "missing_in_library": [], "not_found": []}
    library = bpy.path.abspath(settings.library_path)
    link = settings.import_mode == 'LINK'
    local = {m.name: m for m in bpy.data.materials if m.library is None}
    mapping = {m.name: m.replacement for m in settings.local_materials if m.replacement}
    todo = {old: new for old, new in mapping.items() if old in local and old != new}
    result["not_found"] = sorted(old for old in mapping if old not in local)
    wanted = sorted(set(todo.values()))
    loaded = {}
    if wanted:
        with bpy.data.libraries.load(library, link=link, relative=link) as (data_from, data_to):
            names = [n for n in wanted if n in set(data_from.materials)]
            data_to.materials = list(names)
        loaded = {n: m for n, m in zip(names, data_to.materials) if m is not None}
    result["missing_in_library"] = sorted(set(wanted) - set(loaded))
    for old_name, new_name in sorted(todo.items()):
        new_mat = loaded.get(new_name)
        old_mat = local[old_name]
        if new_mat is None or new_mat == old_mat:
            continue
        old_mat.user_remap(new_mat)
        old_mat.use_fake_user = False
        bpy.data.materials.remove(old_mat, do_unlink=True)
        result["replaced"].append((old_name, new_name))
    if settings.keep_library_name and not link:
        names = {m.name for m in bpy.data.materials if m.library is None}
        for new_name, mat in loaded.items():
            if mat.name != new_name and new_name not in names:
                mat.name = new_name
                names.add(new_name)
    return result


def _library_path_update(self, _context):
    load_library(self)


# -----------------------------------------------------------------------------
# Properties
# -----------------------------------------------------------------------------

class STBG_PG_gmrep_file(PropertyGroup):
    # "name" holds the file name shown in the list
    filepath: StringProperty(name="File Path", subtype='FILE_PATH')
    enabled: BoolProperty(
        name="Enabled", default=True,
        description="Include this file when scanning and replacing",
    )
    material_count: IntProperty(default=-1)
    status: EnumProperty(
        items=(
            ('NONE', "Not Scanned", ""),
            ('SCANNED', "Scanned", ""),
            ('QUEUED', "Queued", ""),
            ('RUNNING', "Processing", ""),
            ('DONE', "Done", ""),
            ('SKIPPED', "Skipped", ""),
            ('ERROR', "Error", ""),
        ),
        default='NONE',
    )
    message: StringProperty()


class STBG_PG_gmrep_source(PropertyGroup):
    # "name" holds the absolute path of the file that contains the material
    pass


class STBG_PG_gmrep_library_material(PropertyGroup):
    # "name" holds the material name inside the library file
    pass


class STBG_PG_gmrep_material(PropertyGroup):
    # "name" holds the material name (identical in every source file)
    sources: CollectionProperty(type=STBG_PG_gmrep_source)
    replacement: StringProperty(
        name="Replacement",
        description="Library material that will replace this material in every file it is used in",
    )


class STBG_PG_gmrep_settings(PropertyGroup):
    files: CollectionProperty(type=STBG_PG_gmrep_file)
    files_index: IntProperty(name="Active File")

    materials: CollectionProperty(type=STBG_PG_gmrep_material)
    materials_index: IntProperty(name="Active Material")

    library_path: StringProperty(
        name="Library",
        description=".blend file that provides the replacement materials",
        subtype='FILE_PATH',
        update=_library_path_update,
    )
    library_materials: CollectionProperty(type=STBG_PG_gmrep_library_material)

    import_mode: EnumProperty(
        name="Import Mode",
        items=(
            ('APPEND', "Append", "Copy the library materials into each file", 'APPEND_BLEND', 0),
            ('LINK', "Link", "Link the library materials (files keep a reference to the library)", 'LINK_BLEND', 1),
        ),
        default='APPEND',
    )
    keep_library_name: BoolProperty(
        name="Keep Library Names",
        description="Rename appended materials back to their exact library name "
                    "(removes the .001 suffix when the old material had the same name)",
        default=True,
    )
    make_backup: BoolProperty(
        name="Create Backups",
        description="Copy each file into a '%s' folder next to it before modifying it" % BACKUP_DIR_NAME,
        default=True,
    )
    show_sources: BoolProperty(name="Show Files", default=True)
    show_file_details: BoolProperty(name="Show Details", default=False)

    # Prepare > 03 Materials: the materials of the open file.
    local_materials: CollectionProperty(type=STBG_PG_gmrep_material)
    local_index: IntProperty(name="Active Material")
    local_replaced: IntProperty(default=0, description="Materials replaced in this file")


class STBG_PG_gmrep_runtime(PropertyGroup):
    is_running: BoolProperty(default=False)
    cancel_requested: BoolProperty(default=False)
    progress: FloatProperty(default=0.0, min=0.0, max=1.0, subtype='FACTOR')
    status_text: StringProperty()


# -----------------------------------------------------------------------------
# UI Lists
# -----------------------------------------------------------------------------

STATUS_ICONS = {
    'NONE': 'BLANK1',
    'SCANNED': 'BLANK1',
    'QUEUED': 'TIME',
    'RUNNING': 'FILE_REFRESH',
    'DONE': 'CHECKMARK',
    'SKIPPED': 'REMOVE',
    'ERROR': 'ERROR',
}


class STBG_UL_gmrep_files(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            row = layout.row(align=True)
            row.prop(item, "enabled", text="")
            sub = row.row(align=True)
            sub.active = item.enabled
            sub.label(text=item.name, icon='FILE_BLEND')
            right = sub.row(align=True)
            right.alignment = 'RIGHT'
            if item.material_count >= 0:
                right.label(text=str(item.material_count), icon='MATERIAL')
            right.label(text="", icon=STATUS_ICONS.get(item.status, 'BLANK1'))
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.label(text="", icon='FILE_BLEND')

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        helper = bpy.types.UI_UL_list
        flags = []
        if self.filter_name:
            flags = helper.filter_items_by_name(self.filter_name, self.bitflag_filter_item, items, "name")
        if not flags:
            flags = [self.bitflag_filter_item] * len(items)
        order = helper.sort_items_by_name(items, "name") if self.use_filter_sort_alpha else []
        return flags, order


class STBG_UL_gmrep_local(UIList):
    """Materials of the open file: name > library material."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        split = layout.split(factor=0.48, align=True)
        split.label(text=item.name, icon='MATERIAL')
        right = split.row(align=True)
        right.alert = bool(item.replacement) and len(data.library_materials) > 0 \
            and item.replacement not in data.library_materials
        right.prop_search(item, "replacement", data, "library_materials", text="",
                          icon='FORWARD' if item.replacement else 'NONE')


class STBG_UL_gmrep_materials(UIList):
    filter_state: EnumProperty(
        name="Show",
        items=(
            ('ALL', "All", "Show every material"),
            ('MAPPED', "Mapped", "Only materials with a replacement"),
            ('UNMAPPED', "Unmapped", "Only materials without a replacement"),
        ),
        default='ALL',
    )
    filter_shared: BoolProperty(
        name="Shared Only",
        description="Only show materials found in more than one file",
        default=False,
    )

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        settings = data
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            split = layout.split(factor=0.5, align=True)
            left = split.row(align=True)
            left.label(text=item.name, icon='MATERIAL')
            count = left.row(align=True)
            count.alignment = 'RIGHT'
            count.label(text="%d" % len(item.sources), icon='FILE_BLEND')

            right = split.row(align=True)
            missing = bool(item.replacement) and len(settings.library_materials) > 0 \
                and item.replacement not in settings.library_materials
            right.alert = missing
            right.prop_search(item, "replacement", settings, "library_materials",
                              text="", icon='FORWARD' if item.replacement else 'NONE')
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.label(text="", icon='MATERIAL')

    def draw_filter(self, context, layout):
        row = layout.row(align=True)
        row.prop(self, "filter_name", text="")
        row.prop(self, "use_filter_invert", text="", icon='ARROW_LEFTRIGHT')
        row.separator()
        row.prop(self, "use_filter_sort_alpha", text="", icon='SORTALPHA')
        row.prop(self, "use_filter_sort_reverse", text="",
                 icon='SORT_DESC' if self.use_filter_sort_reverse else 'SORT_ASC')
        row = layout.row(align=True)
        row.prop(self, "filter_state", expand=True)
        row.separator()
        row.prop(self, "filter_shared", text="", icon='LINKED')

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        helper = bpy.types.UI_UL_list
        visible = self.bitflag_filter_item
        flags = []
        if self.filter_name:
            flags = helper.filter_items_by_name(self.filter_name, visible, items, "name")
        if not flags:
            flags = [visible] * len(items)
        for i, item in enumerate(items):
            if self.filter_state == 'MAPPED' and not item.replacement:
                flags[i] &= ~visible
            elif self.filter_state == 'UNMAPPED' and item.replacement:
                flags[i] &= ~visible
            if self.filter_shared and len(item.sources) < 2:
                flags[i] &= ~visible
        order = helper.sort_items_by_name(items, "name") if self.use_filter_sort_alpha else []
        return flags, order


# -----------------------------------------------------------------------------
# Operators - target files
# -----------------------------------------------------------------------------

class STBG_OT_gmrep_add_files(Operator):
    """Add one or more .blend files to the target list"""
    bl_idname = "stbg_render.gmrep_add_files"
    bl_label = "Add .blend Files"
    bl_options = {'REGISTER', 'UNDO'}

    files: CollectionProperty(type=OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})
    filter_glob: StringProperty(default="*.blend", options={'HIDDEN'})
    filter_blender: BoolProperty(default=True, options={'HIDDEN'})
    filter_folder: BoolProperty(default=True, options={'HIDDEN'})
    scan_after: BoolProperty(
        name="Scan After Adding", default=True,
        description="Rescan all target files after adding",
    )

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        settings = get_settings(context)
        added = 0
        for entry in self.files:
            if entry.name and add_target_file(settings, os.path.join(self.directory, entry.name)):
                added += 1
        if self.scan_after and added:
            scan_targets(settings)
        self.report({'INFO'}, "Added %d file(s)" % added)
        return {'FINISHED'}


class STBG_OT_gmrep_add_folder(Operator):
    """Add every .blend file inside a folder to the target list"""
    bl_idname = "stbg_render.gmrep_add_folder"
    bl_label = "Add Folder"
    bl_options = {'REGISTER', 'UNDO'}

    directory: StringProperty(subtype='DIR_PATH')
    filter_folder: BoolProperty(default=True, options={'HIDDEN'})
    recursive: BoolProperty(name="Include Subfolders", default=False)
    scan_after: BoolProperty(name="Scan After Adding", default=True)

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        settings = get_settings(context)
        root = bpy.path.abspath(self.directory)
        if not os.path.isdir(root):
            self.report({'ERROR'}, "Folder not found")
            return {'CANCELLED'}
        paths = []
        if self.recursive:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d != BACKUP_DIR_NAME]
                paths.extend(os.path.join(dirpath, f) for f in filenames)
        else:
            paths = [os.path.join(root, f) for f in os.listdir(root)]
        added = 0
        for path in sorted(paths):
            if os.path.isfile(path) and add_target_file(settings, path):
                added += 1
        if self.scan_after and added:
            scan_targets(settings)
        self.report({'INFO'}, "Added %d file(s)" % added)
        return {'FINISHED'}


class STBG_OT_gmrep_remove_file(Operator):
    """Remove the active file from the target list"""
    bl_idname = "stbg_render.gmrep_remove_file"
    bl_label = "Remove File"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return 0 <= s.files_index < len(s.files) and not get_runtime(context).is_running

    def execute(self, context):
        s = get_settings(context)
        s.files.remove(s.files_index)
        s.files_index = min(s.files_index, len(s.files) - 1)
        return {'FINISHED'}


class STBG_OT_gmrep_files_action(Operator):
    """Batch actions on the target file list"""
    bl_idname = "stbg_render.gmrep_files_action"
    bl_label = "File List Action"
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(items=(
        ('ENABLE_ALL', "Enable All", "Enable every file"),
        ('DISABLE_ALL', "Disable All", "Disable every file"),
        ('INVERT', "Invert", "Invert the enabled state of every file"),
        ('REMOVE_MISSING', "Remove Missing", "Remove files that no longer exist on disk"),
        ('CLEAR', "Clear List", "Remove every file and the material list"),
    ))

    @classmethod
    def poll(cls, context):
        return not get_runtime(context).is_running

    def execute(self, context):
        s = get_settings(context)
        if self.action == 'ENABLE_ALL':
            for f in s.files:
                f.enabled = True
        elif self.action == 'DISABLE_ALL':
            for f in s.files:
                f.enabled = False
        elif self.action == 'INVERT':
            for f in s.files:
                f.enabled = not f.enabled
        elif self.action == 'REMOVE_MISSING':
            for i in reversed(range(len(s.files))):
                if not os.path.isfile(bpy.path.abspath(s.files[i].filepath)):
                    s.files.remove(i)
            s.files_index = min(s.files_index, len(s.files) - 1)
        elif self.action == 'CLEAR':
            s.files.clear()
            s.materials.clear()
            s.files_index = 0
            s.materials_index = 0
        return {'FINISHED'}


class STBG_OT_gmrep_scan(Operator):
    """Read all enabled target files and build the condensed material list"""
    bl_idname = "stbg_render.gmrep_scan"
    bl_label = "Scan Files"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return len(get_settings(context).files) > 0 and not get_runtime(context).is_running

    def execute(self, context):
        s = get_settings(context)
        t0 = time.perf_counter()
        scanned, errors, unique = scan_targets(s)
        msg = "Scanned %d file(s): %d unique material(s) (%.2fs)" % (scanned, unique, time.perf_counter() - t0)
        if errors:
            self.report({'WARNING'}, msg + ", %d file(s) could not be read" % errors)
        else:
            self.report({'INFO'}, msg)
        return {'FINISHED'}


# -----------------------------------------------------------------------------
# Operators - library & mapping
# -----------------------------------------------------------------------------

class STBG_OT_gmrep_select_library(Operator):
    """Choose the .blend file that provides the replacement materials"""
    bl_idname = "stbg_render.gmrep_select_library"
    bl_label = "Select Library File"
    bl_options = {'REGISTER', 'UNDO'}

    filepath: StringProperty(subtype='FILE_PATH')
    filter_glob: StringProperty(default="*.blend", options={'HIDDEN'})
    filter_blender: BoolProperty(default=True, options={'HIDDEN'})
    filter_folder: BoolProperty(default=True, options={'HIDDEN'})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        s = get_settings(context)
        s.library_path = os.path.abspath(bpy.path.abspath(self.filepath))  # triggers reload
        ok, msg = load_library(s)
        self.report({'INFO'} if ok else {'ERROR'}, msg)
        return {'FINISHED'} if ok else {'CANCELLED'}


class STBG_OT_gmrep_reload_library(Operator):
    """Reload the material list of the library file"""
    bl_idname = "stbg_render.gmrep_reload_library"
    bl_label = "Reload Library"

    @classmethod
    def poll(cls, context):
        return bool(get_settings(context).library_path)

    def execute(self, context):
        ok, msg = load_library(get_settings(context))
        self.report({'INFO'} if ok else {'ERROR'}, msg)
        return {'FINISHED'} if ok else {'CANCELLED'}


class STBG_OT_gmrep_auto_match(Operator):
    """Map every material to the library material with exactly the same name"""
    bl_idname = "stbg_render.gmrep_auto_match"
    bl_label = "Auto-Match by Name"
    bl_options = {'REGISTER', 'UNDO'}

    overwrite: BoolProperty(
        name="Overwrite Existing", default=False,
        description="Also replace mappings that were already set",
    )

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return len(s.materials) > 0 and len(s.library_materials) > 0

    def execute(self, context):
        s = get_settings(context)
        count = 0
        for mat in s.materials:
            if mat.replacement and not self.overwrite:
                continue
            if mat.name in s.library_materials:
                mat.replacement = mat.name
                count += 1
        self.report({'INFO'}, "Matched %d material(s)" % count)
        return {'FINISHED'}


class STBG_OT_gmrep_clear_mapping(Operator):
    """Clear the replacement of the active material, or of all materials"""
    bl_idname = "stbg_render.gmrep_clear_mapping"
    bl_label = "Clear Replacement"
    bl_options = {'REGISTER', 'UNDO'}

    all: BoolProperty(name="All", default=False)

    @classmethod
    def poll(cls, context):
        return len(get_settings(context).materials) > 0

    def execute(self, context):
        s = get_settings(context)
        if self.all:
            for mat in s.materials:
                mat.replacement = ""
        elif 0 <= s.materials_index < len(s.materials):
            s.materials[s.materials_index].replacement = ""
        return {'FINISHED'}


class STBG_OT_gmrep_scan_local(Operator):
    """Read the materials used in the open file"""
    bl_idname = "stbg_render.gmrep_scan_local"
    bl_label = "Read Materials"

    def execute(self, context):
        s = get_settings(context)
        count = scan_local(s)
        if s.library_path and not s.library_materials:
            load_library(s)
        self.report({'INFO'}, "%d material(s) in this file" % count)
        return {'FINISHED'}


class STBG_OT_gmrep_match_local(Operator):
    """Map every material of the open file to the library material with the same name (also 'Name.001' to 'Name')"""
    bl_idname = "stbg_render.gmrep_match_local"
    bl_label = "Auto-Match"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return len(s.local_materials) > 0 and len(s.library_materials) > 0

    def execute(self, context):
        s = get_settings(context)
        count = 0
        for mat in s.local_materials:
            if mat.replacement:
                continue
            base = mat.name
            if base not in s.library_materials and "." in base and base.rsplit(".", 1)[1].isdigit():
                base = base.rsplit(".", 1)[0]
            if base in s.library_materials and base != mat.name:
                mat.replacement = base
                count += 1
        self.report({'INFO'}, "Matched %d material(s)" % count)
        return {'FINISHED'}


class STBG_OT_gmrep_replace_local(Operator):
    """Replace the mapped materials in the open file with the library materials (Ctrl+Z undoes it)"""
    bl_idname = "stbg_render.gmrep_replace_local"
    bl_label = "Replace"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return any(m.replacement and m.replacement != m.name for m in s.local_materials) \
            and os.path.isfile(bpy.path.abspath(s.library_path))

    def execute(self, context):
        s = get_settings(context)
        try:
            result = replace_local(s)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.report({'ERROR'}, "Replace failed: %s" % exc)
            return {'CANCELLED'}
        s.local_replaced += len(result["replaced"])
        scan_local(s)
        for item in s.local_materials:
            item.replacement = ""
        msg = "Replaced %d material(s)" % len(result["replaced"])
        if result["missing_in_library"]:
            msg += "; not in the library: " + ", ".join(result["missing_in_library"])
        self.report({'WARNING'} if result["missing_in_library"] else {'INFO'}, msg)
        return {'FINISHED'}


class STBG_OT_gmrep_write_report(Operator):
    """Write the condensed material list to a text block (Text Editor)"""
    bl_idname = "stbg_render.gmrep_write_report"
    bl_label = "Write Report"

    @classmethod
    def poll(cls, context):
        return len(get_settings(context).materials) > 0

    def execute(self, context):
        s = get_settings(context)
        lines = ["GMRep material report  -  %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
                 "Library: %s" % (s.library_path or "-"), ""]
        for f in s.files:
            lines.append("[%s] %s  (%s)" % ("x" if f.enabled else " ", f.filepath,
                                           f.message or f.status.lower()))
        lines.append("")
        for mat in s.materials:
            lines.append("%s  ->  %s   (%d file(s))" % (mat.name, mat.replacement or "-", len(mat.sources)))
            for src in mat.sources:
                lines.append("      %s" % src.name)
        text = bpy.data.texts.get(REPORT_TEXT_NAME) or bpy.data.texts.new(REPORT_TEXT_NAME)
        text.clear()
        text.write("\n".join(lines) + "\n")
        self.report({'INFO'}, "Report written to text block '%s'" % REPORT_TEXT_NAME)
        return {'FINISHED'}


# -----------------------------------------------------------------------------
# Operator - apply (modal, one background Blender per file)
# -----------------------------------------------------------------------------

def prepare_jobs(context):
    """Validate the setup. Returns (jobs, problems, warnings)."""
    s = get_settings(context)
    problems, warnings, jobs = [], [], []

    library = os.path.abspath(bpy.path.abspath(s.library_path)) if s.library_path else ""
    if not library or not os.path.isfile(library):
        problems.append("Select a valid library file")
    if not bpy.app.binary_path or not os.path.isfile(bpy.app.binary_path):
        problems.append("Blender executable not found")
    if mapped_count(s) == 0:
        problems.append("No material has a replacement assigned")
    if problems:
        return jobs, problems, warnings

    per_file = collect_mapping_per_file(s)
    current = norm_path(bpy.data.filepath) if bpy.data.filepath else ""
    lib_key = norm_path(library)
    for item in s.files:
        if not item.enabled:
            continue
        key = norm_path(item.filepath)
        mapping = per_file.get(key)
        if not mapping:
            continue
        if key == current:
            warnings.append("%s is the open file and will be skipped" % item.name)
            continue
        if key == lib_key:
            warnings.append("%s is the library file and will be skipped" % item.name)
            continue
        if not os.path.isfile(item.filepath):
            warnings.append("%s not found, skipped" % item.name)
            continue
        jobs.append({
            "target": os.path.abspath(item.filepath),
            "name": item.name,
            "library": library,
            "mapping": mapping,
            "link": s.import_mode == 'LINK',
            "keep_name": s.keep_library_name,
        })
    if not jobs and not problems:
        problems.append("No enabled file uses a mapped material (scan the files first)")
    return jobs, problems, warnings


class STBG_OT_gmrep_apply(Operator):
    """Replace the mapped materials in every enabled target file and save them"""
    bl_idname = "stbg_render.gmrep_apply"
    bl_label = "Replace Materials"
    bl_options = {'REGISTER'}

    _timer = None

    @classmethod
    def poll(cls, context):
        s = get_settings(context)
        return not get_runtime(context).is_running and len(s.files) > 0 and len(s.materials) > 0

    def invoke(self, context, event):
        jobs, problems, _warnings = prepare_jobs(context)
        if problems:
            for p in problems:
                self.report({'ERROR'}, p)
            return {'CANCELLED'}
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        s = get_settings(context)
        jobs, _problems, warnings = prepare_jobs(context)
        layout = self.layout
        col = layout.column(align=True)
        col.label(text="%d file(s) will be modified and saved." % len(jobs), icon='FILE_BLEND')
        col.label(text="%d material mapping(s) from %s" % (mapped_count(s), os.path.basename(s.library_path)),
                  icon='MATERIAL')
        col.label(text="Mode: %s" % ("Link" if s.import_mode == 'LINK' else "Append"),
                  icon='LINK_BLEND' if s.import_mode == 'LINK' else 'APPEND_BLEND')
        col.label(text="Old materials will be deleted and orphan data purged.", icon='TRASH')
        if s.make_backup:
            col.label(text="Backups go to '%s' next to each file." % BACKUP_DIR_NAME, icon='CHECKMARK')
        else:
            row = col.row()
            row.alert = True
            row.label(text="Backups are disabled. This cannot be undone!", icon='ERROR')
        for w in warnings:
            col.label(text=w, icon='INFO')

    def execute(self, context):
        jobs, problems, warnings = prepare_jobs(context)
        if problems:
            for p in problems:
                self.report({'ERROR'}, p)
            return {'CANCELLED'}
        for w in warnings:
            self.report({'WARNING'}, w)

        s = get_settings(context)
        rt = get_runtime(context)
        self._scene = context.scene
        self._jobs = jobs
        self._total = len(jobs)
        self._done = 0
        self._proc = None
        self._log_fh = None
        self._current = None
        self._log = ["GMRep run  -  %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
                     "Library: %s" % jobs[0]["library"], ""]
        self._stats = {"ok": 0, "unchanged": 0, "error": 0, "replaced": 0}
        self._backup = s.make_backup
        self._stamp = time.strftime("%Y%m%d-%H%M%S")
        self._tmpdir = tempfile.mkdtemp(prefix="gmrep_")
        self._worker = os.path.join(self._tmpdir, "gmrep_worker.py")
        with open(self._worker, "w", encoding="utf-8") as fh:
            fh.write(WORKER_SCRIPT)

        for job in jobs:
            item = find_file_item(s, job["target"])
            if item:
                item.status = 'QUEUED'
                item.message = "Waiting..."

        rt.is_running = True
        rt.cancel_requested = False
        rt.progress = 0.0
        rt.status_text = "Starting..."

        wm = context.window_manager
        wm.progress_begin(0, self._total)
        self._timer = wm.event_timer_add(0.2, window=context.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    # -- modal loop -----------------------------------------------------------

    def modal(self, context, event):
        rt = get_runtime(context)
        if event.type == 'ESC' or rt.cancel_requested:
            self._cancel(context)
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}

        if self._proc is None:
            if not self._jobs:
                self._finish(context)
                return {'FINISHED'}
            self._start_next(context)
        else:
            code = self._proc.poll()
            if code is not None:
                self._collect(context, code)
        redraw('VIEW_3D')
        return {'PASS_THROUGH'}

    def _item(self, path):
        return find_file_item(self._scene.stbg_gmrep, path)

    def _start_next(self, context):
        job = self._jobs.pop(0)
        self._current = job
        rt = get_runtime(context)
        rt.status_text = "Processing %d/%d: %s" % (self._done + 1, self._total, job["name"])
        item = self._item(job["target"])
        if item:
            item.status = 'RUNNING'
            item.message = "Processing..."

        if self._backup:
            try:
                folder = os.path.join(os.path.dirname(job["target"]), BACKUP_DIR_NAME)
                os.makedirs(folder, exist_ok=True)
                stem, ext = os.path.splitext(job["name"])
                shutil.copy2(job["target"], os.path.join(folder, "%s_%s%s" % (stem, self._stamp, ext)))
            except OSError as exc:
                self._record(job, 'ERROR', "Backup failed: %s" % exc)
                return

        index = self._total - len(self._jobs)
        job_path = os.path.join(self._tmpdir, "job_%03d.json" % index)
        log_path = os.path.join(self._tmpdir, "job_%03d.log" % index)
        with open(job_path, "w", encoding="utf-8") as fh:
            json.dump(job, fh)
        job["log_path"] = log_path

        cmd = [
            bpy.app.binary_path,
            "--background",
            "--factory-startup",
            "--disable-autoexec",
            job["target"],
            "--python-exit-code", "1",
            "--python", self._worker,
            "--", job_path,
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == 'nt' else 0
        try:
            self._log_fh = open(log_path, "w", encoding="utf-8", errors="replace")
            self._proc = subprocess.Popen(cmd, stdout=self._log_fh, stderr=subprocess.STDOUT,
                                          stdin=subprocess.DEVNULL, creationflags=flags)
        except OSError as exc:
            if self._log_fh:
                self._log_fh.close()
                self._log_fh = None
            self._record(job, 'ERROR', "Could not start Blender: %s" % exc)

    def _collect(self, context, code):
        job = self._current
        self._proc = None
        if self._log_fh:
            self._log_fh.close()
            self._log_fh = None
        output = ""
        try:
            with open(job["log_path"], "r", encoding="utf-8", errors="replace") as fh:
                output = fh.read()
        except OSError:
            pass

        result = None
        for line in output.splitlines():
            if line.startswith(RESULT_TAG):
                try:
                    result = json.loads(line[len(RESULT_TAG):])
                except ValueError:
                    pass

        if result is None:
            tail = " | ".join(output.strip().splitlines()[-3:]) or "no output"
            self._record(job, 'ERROR', "Blender exited with code %s: %s" % (code, tail), output)
            return
        if result.get("error"):
            self._record(job, 'ERROR', result["error"], output)
            return

        replaced = result.get("replaced", [])
        missing = result.get("missing_in_library", [])
        leftover = result.get("leftover", [])
        parts = ["%d replaced" % len(replaced),
                 "%d deleted" % result.get("removed", 0),
                 "%d purged" % result.get("purged", 0)]
        if leftover:
            parts.append("%d could not be deleted" % len(leftover))
        if missing:
            parts.append("%d missing in library" % len(missing))
        if not result.get("saved"):
            parts.append("not saved (nothing changed)")
        self._stats["replaced"] += len(replaced)
        status = 'DONE' if result.get("saved") else 'SKIPPED'
        detail = ["    %s  ->  %s" % (a, b) for a, b in replaced]
        detail += ["    missing in library: %s" % m for m in missing]
        detail += ["    NOT deleted: %s" % m for m in leftover]
        self._record(job, status, ", ".join(parts), "\n".join(detail))

    def _record(self, job, status, message, detail=""):
        item = self._item(job["target"])
        if item:
            item.status = status
            item.message = message
        key = {'DONE': "ok", 'SKIPPED': "unchanged"}.get(status, "error")
        self._stats[key] += 1
        self._log.append("[%s] %s: %s" % (status, job["target"], message))
        if detail:
            self._log.append(detail)
        self._done += 1
        self._current = None
        rt = bpy.context.window_manager.stbg_gmrep_runtime
        rt.progress = self._done / max(1, self._total)
        bpy.context.window_manager.progress_update(self._done)

    def _cleanup(self, context):
        wm = context.window_manager
        if self._timer:
            wm.event_timer_remove(self._timer)
            self._timer = None
        wm.progress_end()
        if self._log_fh:
            self._log_fh.close()
            self._log_fh = None
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        rt = get_runtime(context)
        rt.is_running = False
        rt.cancel_requested = False

        text = bpy.data.texts.get(LOG_TEXT_NAME) or bpy.data.texts.new(LOG_TEXT_NAME)
        text.clear()
        text.write("\n".join(self._log) + "\n")

    def _finish(self, context):
        st = self._stats
        get_runtime(context).status_text = (
            "Finished: %d file(s) updated, %d unchanged, %d error(s)" % (st["ok"], st["unchanged"], st["error"]))
        self._log += ["", get_runtime(context).status_text]
        self._cleanup(context)
        # Refresh the material list so it reflects the files on disk now.
        statuses = {norm_path(f.filepath): (f.status, f.message) for f in self._scene.stbg_gmrep.files}
        scan_targets(self._scene.stbg_gmrep)
        for f in self._scene.stbg_gmrep.files:
            prev = statuses.get(norm_path(f.filepath))
            if prev and prev[0] in {'DONE', 'SKIPPED', 'ERROR'}:
                f.status, f.message = prev
        level = {'WARNING'} if st["error"] else {'INFO'}
        self.report(level, get_runtime(context).status_text + " - see text block '%s'" % LOG_TEXT_NAME)
        redraw('VIEW_3D')

    def _cancel(self, context):
        if self._proc is not None:
            try:
                self._proc.kill()
                self._proc.wait(timeout=10)
            except Exception:
                pass
            self._proc = None
            if self._current:
                self._record(self._current, 'ERROR', "Cancelled (file left unchanged)")
        for job in self._jobs:
            item = self._item(job["target"])
            if item:
                item.status = 'SKIPPED'
                item.message = "Cancelled"
        self._jobs = []
        get_runtime(context).status_text = "Cancelled after %d of %d file(s)" % (self._done, self._total)
        self._log += ["", get_runtime(context).status_text]
        self._cleanup(context)
        self.report({'WARNING'}, get_runtime(context).status_text)
        redraw('VIEW_3D')


class STBG_OT_gmrep_cancel(Operator):
    """Stop the replacement after the file currently being processed is aborted"""
    bl_idname = "stbg_render.gmrep_cancel"
    bl_label = "Cancel"

    @classmethod
    def poll(cls, context):
        return get_runtime(context).is_running

    def execute(self, context):
        get_runtime(context).cancel_requested = True
        return {'FINISHED'}


# -----------------------------------------------------------------------------
# Menus
# -----------------------------------------------------------------------------

class STBG_MT_gmrep_files_specials(Menu):
    bl_label = "File List Specials"

    def draw(self, context):
        layout = self.layout
        layout.operator("stbg_render.gmrep_add_folder", icon='FILE_FOLDER')
        layout.separator()
        layout.operator("stbg_render.gmrep_files_action", text="Enable All", icon='CHECKBOX_HLT').action = 'ENABLE_ALL'
        layout.operator("stbg_render.gmrep_files_action", text="Disable All", icon='CHECKBOX_DEHLT').action = 'DISABLE_ALL'
        layout.operator("stbg_render.gmrep_files_action", text="Invert", icon='ARROW_LEFTRIGHT').action = 'INVERT'
        layout.separator()
        layout.operator("stbg_render.gmrep_files_action", text="Remove Missing", icon='ERROR').action = 'REMOVE_MISSING'
        layout.operator("stbg_render.gmrep_files_action", text="Clear List", icon='TRASH').action = 'CLEAR'


class STBG_MT_gmrep_materials_specials(Menu):
    bl_label = "Material List Specials"

    def draw(self, context):
        layout = self.layout
        layout.operator("stbg_render.gmrep_auto_match", icon='AUTO').overwrite = False
        layout.operator("stbg_render.gmrep_auto_match", text="Auto-Match (Overwrite)", icon='AUTO').overwrite = True
        layout.separator()
        layout.operator("stbg_render.gmrep_clear_mapping", text="Clear All Replacements", icon='X').all = True
        layout.separator()
        layout.operator("stbg_render.gmrep_write_report", icon='TEXT')


# -----------------------------------------------------------------------------
# Panels (3D Viewport > Sidebar > STBG_Render > tab GMRep)
# -----------------------------------------------------------------------------

class STBG_PT_gmrep_main(SidebarPanel, Panel):
    bl_idname = "STBG_PT_gmrep_main"
    bl_label = "Global Material Replacer"

    def draw_header(self, context):
        self.layout.label(text="", icon='NODE_MATERIAL')

    def draw(self, context):
        s = get_settings(context)
        rt = get_runtime(context)
        layout = self.layout
        col = layout.column(align=True)
        enabled = sum(1 for f in s.files if f.enabled)
        shared = sum(1 for m in s.materials if len(m.sources) > 1)
        row = col.row(align=True)
        row.label(text="Files: %d / %d" % (enabled, len(s.files)), icon='FILE_BLEND')
        row.label(text="Materials: %d" % len(s.materials), icon='MATERIAL')
        row = col.row(align=True)
        row.label(text="Shared: %d" % shared, icon='LINKED')
        row.label(text="Mapped: %d" % mapped_count(s), icon='FORWARD')

        if rt.is_running or rt.status_text:
            box = layout.box()
            if rt.is_running:
                if hasattr(box, "progress"):
                    box.progress(factor=rt.progress, type='BAR', text=rt.status_text)
                else:
                    box.label(text=rt.status_text, icon='FILE_REFRESH')
                    box.prop(rt, "progress", text="Progress", slider=True)
                box.operator("stbg_render.gmrep_cancel", icon='CANCEL')
            else:
                box.label(text=rt.status_text, icon='INFO')


class STBG_PT_gmrep_files(SidebarPanel, Panel):
    bl_idname = "STBG_PT_gmrep_files"
    bl_label = "1. Target Files"
    bl_parent_id = "STBG_PT_gmrep_main"

    def draw(self, context):
        s = get_settings(context)
        rt = get_runtime(context)
        layout = self.layout
        layout.enabled = not rt.is_running

        row = layout.row()
        row.template_list("STBG_UL_gmrep_files", "", s, "files", s, "files_index", rows=5)
        col = row.column(align=True)
        col.operator("stbg_render.gmrep_add_files", text="", icon='ADD')
        col.operator("stbg_render.gmrep_remove_file", text="", icon='REMOVE')
        col.separator()
        col.menu("STBG_MT_gmrep_files_specials", text="", icon='DOWNARROW_HLT')

        row = layout.row(align=True)
        row.scale_y = 1.3
        row.operator("stbg_render.gmrep_scan", icon='VIEWZOOM')
        row.operator("stbg_render.gmrep_add_folder", text="", icon='FILE_FOLDER')

        if 0 <= s.files_index < len(s.files):
            item = s.files[s.files_index]
            box = layout.box()
            header = box.row()
            header.prop(s, "show_file_details", text=item.name, emboss=False,
                        icon='TRIA_DOWN' if s.show_file_details else 'TRIA_RIGHT')
            if s.show_file_details:
                col = box.column(align=True)
                col.label(text=os.path.dirname(item.filepath), icon='FILE_FOLDER')
                row = col.row()
                row.alert = item.status == 'ERROR'
                row.label(text=item.message or "Not scanned yet",
                          icon=STATUS_ICONS.get(item.status, 'INFO') if item.status != 'NONE' else 'INFO')
                if bpy.data.filepath and norm_path(bpy.data.filepath) == norm_path(item.filepath):
                    col.label(text="This is the open file: it will be skipped", icon='ERROR')


class STBG_PT_gmrep_library(SidebarPanel, Panel):
    bl_idname = "STBG_PT_gmrep_library"
    bl_label = "2. Library File"
    bl_parent_id = "STBG_PT_gmrep_main"

    def draw(self, context):
        s = get_settings(context)
        layout = self.layout
        layout.enabled = not get_runtime(context).is_running

        row = layout.row(align=True)
        row.prop(s, "library_path", text="")
        row.operator("stbg_render.gmrep_reload_library", text="", icon='FILE_REFRESH')

        col = layout.column(align=True)
        if s.library_path:
            if not os.path.isfile(bpy.path.abspath(s.library_path)):
                r = col.row()
                r.alert = True
                r.label(text="Library file not found", icon='ERROR')
            else:
                col.label(text="%d material(s) available" % len(s.library_materials), icon='MATERIAL')
        else:
            col.label(text="Pick the file with the new materials", icon='INFO')


class STBG_PT_gmrep_materials(SidebarPanel, Panel):
    bl_idname = "STBG_PT_gmrep_materials"
    bl_label = "3. Materials"
    bl_parent_id = "STBG_PT_gmrep_main"

    def draw(self, context):
        s = get_settings(context)
        layout = self.layout
        layout.enabled = not get_runtime(context).is_running

        if not s.materials:
            layout.label(text="Add files and press Scan Files", icon='INFO')
            return

        split = layout.split(factor=0.5)
        split.label(text="Material  /  Files")
        split.label(text="Replace With")

        row = layout.row()
        row.template_list("STBG_UL_gmrep_materials", "", s, "materials", s, "materials_index", rows=8)
        col = row.column(align=True)
        col.operator("stbg_render.gmrep_auto_match", text="", icon='AUTO').overwrite = False
        col.operator("stbg_render.gmrep_clear_mapping", text="", icon='X').all = False
        col.separator()
        col.menu("STBG_MT_gmrep_materials_specials", text="", icon='DOWNARROW_HLT')

        if not (0 <= s.materials_index < len(s.materials)):
            return
        mat = s.materials[s.materials_index]
        box = layout.box()
        col = box.column(align=True)
        col.label(text=mat.name, icon='MATERIAL')
        row = col.row(align=True)
        missing = bool(mat.replacement) and len(s.library_materials) > 0 \
            and mat.replacement not in s.library_materials
        row.alert = missing
        row.prop_search(mat, "replacement", s, "library_materials", text="Replace With", icon='FORWARD')
        if missing:
            col.label(text="Not found in the library file", icon='ERROR')

        col = box.column(align=True)
        col.prop(s, "show_sources", emboss=False,
                 text="Found in %d file(s)" % len(mat.sources),
                 icon='TRIA_DOWN' if s.show_sources else 'TRIA_RIGHT')
        if s.show_sources:
            limit = 12
            for i, src in enumerate(mat.sources):
                if i >= limit:
                    col.label(text="... and %d more" % (len(mat.sources) - limit))
                    break
                col.label(text=os.path.basename(src.name), icon='FILE_BLEND')


class STBG_PT_gmrep_apply(SidebarPanel, Panel):
    bl_idname = "STBG_PT_gmrep_apply"
    bl_label = "4. Replace"
    bl_parent_id = "STBG_PT_gmrep_main"

    def draw(self, context):
        s = get_settings(context)
        rt = get_runtime(context)
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        col = layout.column()
        col.enabled = not rt.is_running
        col.prop(s, "import_mode", expand=True)
        sub = col.column(heading="Options")
        row = sub.row()
        row.active = s.import_mode == 'APPEND'
        row.prop(s, "keep_library_name")
        sub.prop(s, "make_backup")

        per_file = collect_mapping_per_file(s)
        n_files = sum(1 for f in s.files if f.enabled and norm_path(f.filepath) in per_file)
        layout.use_property_split = False
        info = layout.column(align=True)
        info.label(text="%d mapping(s) affect %d file(s)" % (mapped_count(s), n_files), icon='INFO')
        info.label(text="Replaced materials are deleted and purged", icon='TRASH')

        row = layout.row()
        row.scale_y = 1.6
        if rt.is_running:
            row.operator("stbg_render.gmrep_cancel", text="Cancel", icon='CANCEL')
        else:
            row.operator("stbg_render.gmrep_apply", icon='PLAY')


# -----------------------------------------------------------------------------
# Registration
# -----------------------------------------------------------------------------

classes = (
    STBG_PG_gmrep_file,
    STBG_PG_gmrep_source,
    STBG_PG_gmrep_library_material,
    STBG_PG_gmrep_material,
    STBG_PG_gmrep_settings,
    STBG_PG_gmrep_runtime,
    STBG_UL_gmrep_files,
    STBG_UL_gmrep_materials,
    STBG_UL_gmrep_local,
    STBG_OT_gmrep_scan_local,
    STBG_OT_gmrep_match_local,
    STBG_OT_gmrep_replace_local,
    STBG_OT_gmrep_add_files,
    STBG_OT_gmrep_add_folder,
    STBG_OT_gmrep_remove_file,
    STBG_OT_gmrep_files_action,
    STBG_OT_gmrep_scan,
    STBG_OT_gmrep_select_library,
    STBG_OT_gmrep_reload_library,
    STBG_OT_gmrep_auto_match,
    STBG_OT_gmrep_clear_mapping,
    STBG_OT_gmrep_write_report,
    STBG_OT_gmrep_apply,
    STBG_OT_gmrep_cancel,
    STBG_MT_gmrep_files_specials,
    STBG_MT_gmrep_materials_specials,
    STBG_PT_gmrep_main,
    STBG_PT_gmrep_files,
    STBG_PT_gmrep_library,
    STBG_PT_gmrep_materials,
    STBG_PT_gmrep_apply,
)


_register_classes, _unregister_classes = bpy.utils.register_classes_factory(classes)


def register():
    _register_classes()
    bpy.types.Scene.stbg_gmrep = PointerProperty(type=STBG_PG_gmrep_settings)
    bpy.types.WindowManager.stbg_gmrep_runtime = PointerProperty(type=STBG_PG_gmrep_runtime)


def unregister():
    for owner, key in ((bpy.types.WindowManager, "stbg_gmrep_runtime"),
                       (bpy.types.Scene, "stbg_gmrep")):
        if hasattr(owner, key):
            delattr(owner, key)
    _unregister_classes()
