bl_info = {
    "name": "Environment Toolkit",
    "author": "Tu nombre",
    "version": (0, 9, 0),
    "blender": (5, 0, 1),
    "location": "View3D > Sidebar > Environment",
    "description": "Inventario visual con edición de recursos y resumen de elementos pendientes",
    "category": "3D View",
}

import bpy
import os
import re
import uuid
import bpy.utils.previews

from bpy.types import Operator, Panel, PropertyGroup
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
    PointerProperty,
)
from mathutils import Vector
from mathutils.geometry import intersect_line_plane
from bpy_extras import view3d_utils
from bpy.app.handlers import persistent


# ============================================================================
# 1. PERFILES PREDETERMINADOS DE ESCENARIO
# ============================================================================

# Cada escenario contiene necesidades iniciales. Son filas del inventario,
# no modelos 3D: el usuario tendrá que asignarles un archivo y una imagen.
# Formato: (id, nombre, categoría, descripción, mínimo, máximo)

SCENARIO_PROFILES = {
    "FOREST": [
        ("tree", "Árbol", "Vegetación", "Árbol para poblar el entorno forestal.", 8, 20),
        ("rock", "Roca", "Naturaleza", "Rocas para aportar variedad al terreno.", 4, 12),
        ("bush", "Arbusto", "Vegetación", "Vegetación baja para rellenar el escenario.", 6, 18),
        ("log", "Tronco", "Naturaleza", "Troncos caídos o elementos de madera natural.", 2, 8),
    ],
    "VILLAGE": [
        ("house", "Casa", "Estructura", "Edificios que forman el pueblo.", 3, 10),
        ("barrel", "Barril", "Decoración", "Barriles para decorar calles y edificios.", 3, 10),
        ("crate", "Caja", "Decoración", "Cajas y contenedores de madera.", 4, 12),
        ("lamppost", "Farola", "Iluminación", "Farolas para iluminar las calles.", 2, 8),
    ],
    "DUNGEON": [
        ("pillar", "Pilar", "Estructura", "Pilares para la arquitectura de la mazmorra.", 4, 12),
        ("torch", "Antorcha", "Iluminación", "Antorchas para iluminar pasillos y salas.", 4, 10),
        ("chest", "Cofre", "Decoración", "Cofres y contenedores de objetos.", 1, 4),
        ("barrel", "Barril", "Decoración", "Barriles para decorar las salas.", 2, 8),
    ],
}

SCENARIO_ITEMS = [
    ("NONE", "Seleccionar escenario", "Selecciona primero el tipo de entorno."),
    ("FOREST", "Bosque", "Entorno natural con árboles, rocas y vegetación."),
    ("VILLAGE", "Pueblo", "Entorno construido con casas y decoración."),
    ("DUNGEON", "Mazmorra", "Entorno interior con pilares, antorchas y cofres."),
]

MODEL_EXTENSIONS = {".blend", ".obj"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}

# Teclas admitidas para configurar el atajo del operador de centrado.
SHORTCUT_KEY_TYPES = (
    *tuple(chr(code) for code in range(ord("A"), ord("Z") + 1)),
    "ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE",
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
    "SPACE", "TAB", "HOME", "END", "PAGE_UP", "PAGE_DOWN",
    "UP_ARROW", "DOWN_ARROW", "LEFT_ARROW", "RIGHT_ARROW",
)

_ADDON_KEYMAPS = []


# ============================================================================
# 2. PREVISUALIZACIONES DE IMÁGENES
# ============================================================================

_PREVIEW_COLLECTION = None


def preview_collection():
    global _PREVIEW_COLLECTION
    if _PREVIEW_COLLECTION is None:
        _PREVIEW_COLLECTION = bpy.utils.previews.new()
    return _PREVIEW_COLLECTION


def get_image_icon(image_path):
    """Carga una imagen como icono de Blender y devuelve su icon_id."""
    if not image_path:
        return 0

    resolved_path = bpy.path.abspath(image_path)
    if not os.path.isfile(resolved_path):
        return 0

    collection = preview_collection()
    key = os.path.normcase(os.path.abspath(resolved_path))

    if key not in collection:
        try:
            collection.load(key, resolved_path, "IMAGE")
        except Exception as exc:
            print(f"[Environment Toolkit] No se pudo cargar la imagen {resolved_path}: {exc}")
            return 0

    return collection[key].icon_id


# ============================================================================
# 3. FUNCIONES AUXILIARES DEL INVENTARIO
# ============================================================================


def make_uid():
    return uuid.uuid4().hex


def find_item(scene, item_uid):
    for item in scene.etk_items:
        if item.uid == item_uid:
            return item
    return None


def items_for_current_scenario(scene):
    return [item for item in scene.etk_items if item.scenario_id == scene.etk_scenario]


def ensure_scenario_profile(scene, scenario_id):
    """Crea las cuatro filas predeterminadas y limpia el quinto recurso antiguo de v0.4."""
    if scenario_id not in SCENARIO_PROFILES:
        return

    # Al actualizar desde v0.4, elimina solo la quinta fila predeterminada antigua.
    # Los objetos personalizados del usuario se conservan.
    legacy_extra_uids = {
        "FOREST": {"forest_flower"},
        "VILLAGE": {"village_bench"},
        "DUNGEON": {"dungeon_bones"},
    }
    obsolete_uids = legacy_extra_uids.get(scenario_id, set())
    for index in reversed(range(len(scene.etk_items))):
        old_item = scene.etk_items[index]
        if old_item.scenario_id == scenario_id and old_item.uid in obsolete_uids:
            scene.etk_items.remove(index)

    existing_uids = {item.uid for item in scene.etk_items}

    for item_id, name, category, description, min_count, max_count in SCENARIO_PROFILES[scenario_id]:
        uid = f"{scenario_id.lower()}_{item_id}"
        if uid in existing_uids:
            continue

        item = scene.etk_items.add()
        item.uid = uid
        item.scenario_id = scenario_id
        item.name = name
        item.category = category
        item.description = description
        item.min_count = min_count
        item.max_count = max_count
        item.model_path = ""
        item.image_path = ""
        item.scale_factor = 1.0
        item.align_to_ground = True
        existing_uids.add(uid)


def get_scenario_settings(scene, scenario_id, create=True):
    """Devuelve la configuración guardada para un escenario concreto."""
    for settings in scene.etk_scenario_settings:
        if settings.scenario_id == scenario_id:
            return settings

    if not create:
        return None

    settings = scene.etk_scenario_settings.add()
    settings.scenario_id = scenario_id
    return settings


def cleanup_legacy_terrain_anchors(scene):
    """Elimina los Empty automáticos heredados de v0.5, nunca Terrain del usuario."""
    for settings in scene.etk_scenario_settings:
        old_terrain = settings.terrain_object
        if old_terrain is not None and old_terrain.get("etk_is_terrain_anchor", False):
            settings.terrain_object = None
            datablock = bpy.data.objects.get(old_terrain.name)
            if datablock is not None:
                bpy.data.objects.remove(datablock, do_unlink=True)



def update_terrain_visibility(scene, active_scenario):
    """Muestra solo el Terrain asignado al escenario activo.

    También elimina los Empty de referencia automáticos que pudiera haber creado
    Environment Toolkit v0.5, para que la actualización no deje un Terrain falso
    ni preseleccionado.
    """
    active_terrain_names = {
        settings.terrain_object.name
        for settings in scene.etk_scenario_settings
        if settings.scenario_id == active_scenario and settings.terrain_object is not None
        and settings.terrain_object.name in scene.objects
    }
    all_terrain_names = {
        settings.terrain_object.name
        for settings in scene.etk_scenario_settings
        if settings.terrain_object is not None and settings.terrain_object.name in scene.objects
    }

    for terrain_name in all_terrain_names:
        terrain = bpy.data.objects.get(terrain_name)
        if terrain is not None and terrain.name in scene.objects:
            try:
                terrain.hide_set(terrain_name not in active_terrain_names)
            except RuntimeError:
                pass


def on_scenario_changed(scene, context):
    cleanup_legacy_terrain_anchors(scene)
    if scene.etk_scenario != "NONE":
        ensure_scenario_profile(scene, scene.etk_scenario)
        get_scenario_settings(scene, scene.etk_scenario, create=True)
    update_terrain_visibility(scene, scene.etk_scenario)


def resolved_file_path(path):
    return bpy.path.abspath(path.strip()) if path else ""


def validate_model_and_image(model_path, image_path):
    model_path = resolved_file_path(model_path)
    image_path = resolved_file_path(image_path)

    if not model_path or not os.path.isfile(model_path):
        return False, "Selecciona un archivo de modelo 3D que exista."

    if os.path.splitext(model_path)[1].lower() not in MODEL_EXTENSIONS:
        return False, "El modelo debe ser un archivo .blend o .obj."

    if not image_path or not os.path.isfile(image_path):
        return False, "Selecciona una imagen de vista previa que exista."

    if os.path.splitext(image_path)[1].lower() not in IMAGE_EXTENSIONS:
        return False, "La imagen debe ser PNG, JPG, JPEG, WEBP, TIF o BMP."

    return True, ""


def asset_root_has_geometry(root):
    """Comprueba que la colocación todavía contiene al menos una malla."""
    stack = [root]
    visited = set()
    while stack:
        obj = stack.pop()
        if obj is None or obj.name in visited:
            continue
        visited.add(obj.name)
        if obj.type == "MESH" and obj.data is not None:
            return True
        stack.extend(list(obj.children))
    return False


def count_placed_items(scene, item_uid):
    """Recalcula en cada dibujado cuántas instancias siguen presentes.

    Las mallas importadas comparten un ID de instancia. Así el contador sigue
    siendo correcto si el usuario borra la raíz Empty pero deja una pieza, y baja
    a cero cuando elimina la última malla del recurso.
    """
    instances_with_geometry = set()
    legacy_roots = 0

    for obj in scene.objects:
        # Las previsualizaciones modales también reservan una unidad temporalmente.
        # Si se cancela la colocación, sus objetos se eliminan y el contador baja.
        if obj.get("etk_item_uid", "") != item_uid:
            continue
        instance_id = obj.get("etk_instance_uid", "")
        if instance_id:
            if obj.type == "MESH" and obj.data is not None:
                instances_with_geometry.add(instance_id)
        elif obj.get("etk_is_asset_root", False) and asset_root_has_geometry(obj):
            # Compatibilidad con recursos ya colocados en versiones anteriores.
            legacy_roots += 1

    return len(instances_with_geometry) + legacy_roots


def get_missing_requirements(scene):
    """Devuelve (elemento, cantidad_actual, cantidad_faltante) para cada mínimo pendiente."""
    missing = []
    if scene is None or scene.etk_scenario == "NONE":
        return missing

    for item in items_for_current_scenario(scene):
        current = count_placed_items(scene, item.uid)
        deficit = max(0, item.min_count - current)
        if deficit > 0:
            missing.append((item, current, deficit))
    return missing


# ============================================================================
# 4. PROPIEDADES DE CADA ELEMENTO DEL INVENTARIO
# ============================================================================


class ETK_PG_TexturePath(PropertyGroup):
    """Ruta de una textura asociada a un recurso o a un Terrain."""
    path: StringProperty(name="Archivo de textura", subtype="FILE_PATH")


class ETK_PG_InventoryItem(PropertyGroup):
    uid: StringProperty(name="Identificador")
    scenario_id: StringProperty(name="Escenario")
    name: StringProperty(name="Nombre", default="Nuevo objeto")
    category: StringProperty(name="Tipo", default="Decoración")
    description: StringProperty(name="Descripción", default="")

    min_count: IntProperty(name="Mínimo", default=0, min=0, max=10000)
    max_count: IntProperty(name="Máximo", default=10, min=0, max=10000)

    model_path: StringProperty(name="Archivo del modelo (.blend / .obj)", subtype="FILE_PATH")
    image_path: StringProperty(name="Imagen de vista previa", subtype="FILE_PATH")
    texture_paths: CollectionProperty(type=ETK_PG_TexturePath)

    # Las dos propiedades configurables que el usuario puede guardar con el recurso.
    scale_factor: FloatProperty(
        name="Escala de importación",
        description="Multiplicador de escala aplicado al recurso al colocarlo",
        default=1.0,
        min=0.001,
        max=1000.0,
        precision=3,
    )
    align_to_ground: BoolProperty(
        name="Ajustar a suelo",
        description="Coloca la base del modelo sobre el plano de suelo (Z=0)",
        default=True,
    )


class ETK_PG_ScenarioSettings(PropertyGroup):
    """Configuración persistente por escenario, incluido su objeto Terrain."""
    scenario_id: StringProperty(name="Identificador del escenario")
    terrain_object: PointerProperty(
        name="Terrain del escenario",
        description="Objeto cuya posición de origen define el centro del escenario",
        type=bpy.types.Object,
    )
    terrain_model_path: StringProperty(
        name="Modelo del Terrain",
        subtype="FILE_PATH",
        description="Archivo .blend o .obj importado como Terrain",
    )
    terrain_image_path: StringProperty(
        name="Imagen del Terrain",
        subtype="FILE_PATH",
        description="Imagen representativa del Terrain en el panel",
    )
    terrain_texture_paths: CollectionProperty(type=ETK_PG_TexturePath)


# ============================================================================
# 5. OPERADOR: AÑADIR UN OBJETO PERSONALIZADO AL INVENTARIO
# ============================================================================


class ETK_OT_add_inventory_item(Operator):
    bl_idname = "etk.add_inventory_item"
    bl_label = "Añadir objeto al inventario"
    bl_options = {"REGISTER", "UNDO"}

    name: StringProperty(name="Nombre", default="Nuevo objeto")
    category: StringProperty(name="Tipo / categoría", default="Decoración")
    description: StringProperty(name="Descripción", default="")
    min_count: IntProperty(name="Cantidad mínima", default=0, min=0, max=10000)
    max_count: IntProperty(name="Cantidad máxima", default=10, min=0, max=10000)
    model_path: StringProperty(name="Modelo 3D (.blend / .obj)", subtype="FILE_PATH")
    image_path: StringProperty(name="Imagen (.png / .jpg / etc.)", subtype="FILE_PATH")
    scale_factor: FloatProperty(name="Escala de importación", default=1.0, min=0.001, max=1000.0, precision=3)
    align_to_ground: BoolProperty(name="Ajustar a suelo", default=True)

    def invoke(self, context, event):
        if context.scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, width=520)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "name")
        layout.prop(self, "category")
        layout.prop(self, "description")
        layout.separator()
        layout.prop(self, "model_path")
        layout.prop(self, "image_path")
        layout.separator()
        row = layout.row(align=True)
        row.prop(self, "min_count")
        row.prop(self, "max_count")
        layout.separator()
        layout.label(text="Propiedades de importación")
        layout.prop(self, "scale_factor")
        layout.prop(self, "align_to_ground")

    def execute(self, context):
        scene = context.scene

        if scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}

        if not self.name.strip():
            self.report({"WARNING"}, "El objeto necesita un nombre.")
            return {"CANCELLED"}

        if self.max_count < self.min_count:
            self.report({"WARNING"}, "El máximo no puede ser menor que el mínimo.")
            return {"CANCELLED"}

        valid, message = validate_model_and_image(self.model_path, self.image_path)
        if not valid:
            self.report({"ERROR"}, message)
            return {"CANCELLED"}

        item = scene.etk_items.add()
        item.uid = make_uid()
        item.scenario_id = scene.etk_scenario
        item.name = self.name.strip()
        item.category = self.category.strip() or "Sin categoría"
        item.description = self.description.strip()
        item.min_count = self.min_count
        item.max_count = self.max_count
        item.model_path = resolved_file_path(self.model_path)
        item.image_path = resolved_file_path(self.image_path)
        item.scale_factor = self.scale_factor
        item.align_to_ground = self.align_to_ground

        self.report({"INFO"}, f"'{item.name}' añadido al inventario.")
        return {"FINISHED"}


# ============================================================================
# 6. OPERADOR: ASIGNAR MODELO E IMAGEN A UNA NECESIDAD PREDETERMINADA
# ============================================================================


class ETK_OT_assign_inventory_files(Operator):
    bl_idname = "etk.assign_inventory_files"
    bl_label = "Asignar modelo e imagen"
    bl_options = {"REGISTER", "UNDO"}

    item_uid: StringProperty(options={"HIDDEN"})
    model_path: StringProperty(name="Modelo 3D (.blend / .obj)", subtype="FILE_PATH")
    image_path: StringProperty(name="Imagen de vista previa", subtype="FILE_PATH")
    scale_factor: FloatProperty(name="Escala de importación", default=1.0, min=0.001, max=1000.0, precision=3)
    align_to_ground: BoolProperty(name="Ajustar a suelo", default=True)

    def invoke(self, context, event):
        item = find_item(context.scene, self.item_uid)
        if item is None:
            self.report({"ERROR"}, "No se encuentra el elemento del inventario.")
            return {"CANCELLED"}

        self.model_path = item.model_path
        self.image_path = item.image_path
        self.scale_factor = item.scale_factor
        self.align_to_ground = item.align_to_ground
        return context.window_manager.invoke_props_dialog(self, width=520)

    def draw(self, context):
        layout = self.layout
        layout.label(text="Selecciona el modelo 3D y su imagen representativa.")
        layout.prop(self, "model_path")
        layout.prop(self, "image_path")
        layout.separator()
        layout.prop(self, "scale_factor")
        layout.prop(self, "align_to_ground")

    def execute(self, context):
        item = find_item(context.scene, self.item_uid)
        if item is None:
            self.report({"ERROR"}, "No se encuentra el elemento del inventario.")
            return {"CANCELLED"}

        valid, message = validate_model_and_image(self.model_path, self.image_path)
        if not valid:
            self.report({"ERROR"}, message)
            return {"CANCELLED"}

        item.model_path = resolved_file_path(self.model_path)
        item.image_path = resolved_file_path(self.image_path)
        item.scale_factor = self.scale_factor
        item.align_to_ground = self.align_to_ground

        self.report({"INFO"}, f"Modelo e imagen asignados a '{item.name}'.")
        return {"FINISHED"}


# ============================================================================
# 6B. TEXTURAS E INFORMACIÓN DETALLADA DE LOS RECURSOS
# ============================================================================


class ETK_OT_select_item_textures(Operator):
    bl_idname = "etk.select_item_textures"
    bl_label = "Seleccionar texturas"
    bl_description = "Selecciona una o varias texturas para este modelo"

    item_uid: StringProperty(options={"HIDDEN"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN"})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filter_glob: StringProperty(
        default="*.png;*.jpg;*.jpeg;*.webp;*.tif;*.tiff;*.bmp;*.exr;*.tga",
        options={"HIDDEN"},
    )

    def invoke(self, context, event):
        if find_item(context.scene, self.item_uid) is None:
            self.report({"ERROR"}, "No se encuentra el elemento del inventario.")
            return {"CANCELLED"}
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        item = find_item(context.scene, self.item_uid)
        if item is None:
            self.report({"ERROR"}, "No se encuentra el elemento del inventario.")
            return {"CANCELLED"}

        selected = [os.path.join(self.directory, entry.name) for entry in self.files]
        if not selected and self.filepath:
            selected = [self.filepath]

        valid_paths = []
        for path in selected:
            path = resolved_file_path(path)
            if os.path.isfile(path) and os.path.splitext(path)[1].lower() in IMAGE_EXTENSIONS | {".exr", ".tga"}:
                if path not in valid_paths:
                    valid_paths.append(path)

        if not valid_paths:
            self.report({"WARNING"}, "No se seleccionaron archivos de textura válidos.")
            return {"CANCELLED"}

        existing_paths = {resolved_file_path(entry.path) for entry in item.texture_paths}
        added = 0
        for path in valid_paths:
            if path in existing_paths:
                continue
            texture = item.texture_paths.add()
            texture.path = path
            existing_paths.add(path)
            added += 1

        # Las texturas se aplican también a las instancias que ya están en la escena.
        updated_materials = apply_item_textures_to_existing_instances(context.scene, item)
        self.report(
            {"INFO"},
            f"Se añadieron {added} textura(s) a '{item.name}' y se actualizaron {updated_materials} materiales existentes.",
        )
        return {"FINISHED"}


class ETK_OT_remove_item_texture(Operator):
    bl_idname = "etk.remove_item_texture"
    bl_label = "Quitar textura"
    bl_options = {"UNDO"}

    item_uid: StringProperty(options={"HIDDEN"})
    texture_index: IntProperty(options={"HIDDEN"}, min=0)

    def execute(self, context):
        item = find_item(context.scene, self.item_uid)
        if item is None or self.texture_index >= len(item.texture_paths):
            self.report({"WARNING"}, "No se encontró la textura.")
            return {"CANCELLED"}
        item.texture_paths.remove(self.texture_index)
        updated_materials = apply_item_textures_to_existing_instances(context.scene, item)
        self.report(
            {"INFO"},
            f"Textura eliminada. Se actualizaron {updated_materials} materiales existentes.",
        )
        return {"FINISHED"}


class ETK_OT_open_item_details_popup(Operator):
    """Abre un diálogo editable para configurar un recurso del inventario."""
    bl_idname = "etk.open_item_details_popup"
    bl_label = "Configurar objeto"
    bl_description = "Editar descripción, modelo, imagen, texturas y propiedades del recurso"
    bl_options = {"REGISTER", "UNDO"}

    item_uid: StringProperty(options={"HIDDEN"})

    # Copias temporales: los cambios se guardan al pulsar Aceptar.
    name: StringProperty(name="Nombre", default="Nuevo objeto")
    category: StringProperty(name="Tipo / categoría", default="Decoración")
    description: StringProperty(name="Descripción", default="")
    min_count: IntProperty(name="Mínimo", default=0, min=0, max=10000)
    max_count: IntProperty(name="Máximo", default=10, min=0, max=10000)
    model_path: StringProperty(name="Modelo 3D (.blend / .obj)", subtype="FILE_PATH")
    image_path: StringProperty(name="Imagen de vista previa", subtype="FILE_PATH")
    scale_factor: FloatProperty(name="Escala de importación", default=1.0, min=0.001, max=1000.0, precision=3)
    align_to_ground: BoolProperty(name="Ajustar al suelo", default=True)

    def invoke(self, context, event):
        item = find_item(context.scene, self.item_uid)
        if item is None:
            self.report({"ERROR"}, "No se encuentra el elemento del inventario.")
            return {"CANCELLED"}

        self.name = item.name
        self.category = item.category
        self.description = item.description
        self.min_count = item.min_count
        self.max_count = item.max_count
        self.model_path = item.model_path
        self.image_path = item.image_path
        self.scale_factor = item.scale_factor
        self.align_to_ground = item.align_to_ground

        # invoke_props_dialog muestra una ventana confirmable; invoke_popup puede
        # cerrarse inmediatamente cuando se llama desde ciertos botones de panel.
        return context.window_manager.invoke_props_dialog(self, width=620)

    def draw(self, context):
        layout = self.layout
        item = find_item(context.scene, self.item_uid)
        if item is None:
            layout.label(text="El recurso ya no existe.", icon="ERROR")
            return

        layout.label(text="Configuración del recurso", icon="MESH_CUBE")
        layout.prop(self, "name")
        layout.prop(self, "category")
        layout.prop(self, "description")

        counts = layout.row(align=True)
        counts.prop(self, "min_count")
        counts.prop(self, "max_count")

        layout.separator()
        files_box = layout.box()
        files_box.label(text="Archivos del recurso", icon="FILE_FOLDER")
        files_box.prop(self, "model_path")
        files_box.prop(self, "image_path")

        layout.separator()
        texture_box = layout.box()
        texture_header = texture_box.row(align=True)
        texture_header.label(text=f"Texturas ({len(item.texture_paths)})", icon="TEXTURE")
        texture_header.operator_context = "INVOKE_DEFAULT"
        select_textures = texture_header.operator(
            "etk.select_item_textures",
            text="Añadir texturas",
            icon="ADD",
        )
        select_textures.item_uid = item.uid

        if item.texture_paths:
            for index, texture in enumerate(item.texture_paths):
                texture_row = texture_box.row(align=True)
                texture_row.label(text=os.path.basename(texture.path), icon="IMAGE_DATA")
                remove = texture_row.operator("etk.remove_item_texture", text="", icon="X")
                remove.item_uid = item.uid
                remove.texture_index = index
        else:
            texture_box.label(text="No hay texturas asignadas.", icon="INFO")

        layout.separator()
        import_box = layout.box()
        import_box.label(text="Propiedades de importación")
        import_box.prop(self, "scale_factor")
        import_box.prop(self, "align_to_ground")
        layout.label(text="Los cambios se aplican al pulsar Aceptar.", icon="INFO")

        layout.separator()
        remove_item = layout.operator(
            "etk.remove_inventory_item",
            text="Eliminar del inventario",
            icon="TRASH",
        )
        remove_item.item_uid = item.uid

    def execute(self, context):
        item = find_item(context.scene, self.item_uid)
        if item is None:
            self.report({"ERROR"}, "El recurso ya no existe.")
            return {"CANCELLED"}

        if not self.name.strip():
            self.report({"WARNING"}, "El objeto necesita un nombre.")
            return {"CANCELLED"}

        if self.max_count < self.min_count:
            self.report({"WARNING"}, "El máximo no puede ser menor que el mínimo.")
            return {"CANCELLED"}

        model_path = resolved_file_path(self.model_path)
        image_path = resolved_file_path(self.image_path)

        if model_path:
            if not os.path.isfile(model_path):
                self.report({"ERROR"}, "El archivo del modelo no existe.")
                return {"CANCELLED"}
            if os.path.splitext(model_path)[1].lower() not in MODEL_EXTENSIONS:
                self.report({"ERROR"}, "El modelo debe ser .blend o .obj.")
                return {"CANCELLED"}

        if image_path:
            if not os.path.isfile(image_path):
                self.report({"ERROR"}, "El archivo de imagen no existe.")
                return {"CANCELLED"}
            if os.path.splitext(image_path)[1].lower() not in IMAGE_EXTENSIONS:
                self.report({"ERROR"}, "Formato de imagen no compatible.")
                return {"CANCELLED"}

        item.name = self.name.strip()
        item.category = self.category.strip() or "Sin categoría"
        item.description = self.description.strip()
        item.min_count = self.min_count
        item.max_count = self.max_count
        item.model_path = model_path
        item.image_path = image_path
        item.scale_factor = self.scale_factor
        item.align_to_ground = self.align_to_ground

        updated_materials = apply_item_textures_to_existing_instances(context.scene, item)
        self.report(
            {"INFO"},
            f"Se ha actualizado '{item.name}'. Materiales actualizados: {updated_materials}.",
        )
        return {"FINISHED"}


# ============================================================================
# 7. IMPORTAR EL MODELO Y AGRUPARLO BAJO UN EMPTY
# ============================================================================


def remove_objects(objects):
    for obj in list(objects):
        if obj and bpy.data.objects.get(obj.name) is not None:
            bpy.data.objects.remove(obj, do_unlink=True)


def import_model_objects(context, model_path):
    """Importa .blend o .obj y devuelve todos los objetos nuevos."""
    model_path = resolved_file_path(model_path)
    extension = os.path.splitext(model_path)[1].lower()

    before_names = {obj.name for obj in bpy.data.objects}

    if extension == ".blend":
        with bpy.data.libraries.load(model_path, link=False) as (data_from, data_to):
            data_to.objects = list(data_from.objects)

        imported = [obj for obj in data_to.objects if obj is not None]
        if not imported:
            raise RuntimeError("El archivo .blend no contiene objetos.")

        for obj in imported:
            if context.collection not in obj.users_collection:
                context.collection.objects.link(obj)

    elif extension == ".obj":
        if hasattr(bpy.ops.wm, "obj_import"):
            result = bpy.ops.wm.obj_import(filepath=model_path)
        elif hasattr(bpy.ops, "import_scene") and hasattr(bpy.ops.import_scene, "obj"):
            result = bpy.ops.import_scene.obj(filepath=model_path)
        else:
            raise RuntimeError("No se encontró el importador OBJ en esta versión de Blender.")

        if "CANCELLED" in result:
            raise RuntimeError("Blender ha cancelado la importación del archivo OBJ.")

        imported = [obj for obj in bpy.data.objects if obj.name not in before_names]

    else:
        raise RuntimeError("Formato no compatible. Utiliza .blend o .obj.")

    if not imported:
        raise RuntimeError("No se han creado objetos al importar el archivo.")

    return imported



def classify_texture_path(path):
    """Clasifica mapas habituales por palabras en el nombre del archivo."""
    name = re.sub(r"[^a-z0-9]+", "", os.path.splitext(os.path.basename(path))[0].lower())
    if any(token in name for token in ("basecolor", "albedo", "diffuse", "diffusecolor", "colormap")):
        return "BASE_COLOR"
    if "normal" in name or "normalmap" in name or name.endswith("nrm") or "normalgl" in name or "normaldx" in name:
        return "NORMAL"
    if "roughness" in name or "rough" in name:
        return "ROUGHNESS"
    if "metallic" in name or "metalness" in name or "metalmap" in name or name.endswith("metal"):
        return "METALLIC"
    if name.endswith("ao") or "ambientocclusion" in name or "occlusion" in name:
        return "AO"
    if "height" in name or "displacement" in name or "dispmap" in name:
        return "HEIGHT"
    if "opacity" in name or "transparency" in name or name.endswith("alpha"):
        return "ALPHA"
    return "OTHER"


def _connect_material_socket(node_tree, output_socket, input_socket):
    if output_socket is None or input_socket is None:
        return
    for link in list(input_socket.links):
        node_tree.links.remove(link)
    node_tree.links.new(output_socket, input_socket)


def apply_textures_to_material(material, texture_paths):
    """Aplica automáticamente mapas BaseColor, Normal, Roughness, Metallic y AO."""
    if material is None:
        return

    material.use_nodes = True
    node_tree = material.node_tree
    nodes = node_tree.nodes
    links = node_tree.links

    # Elimina únicamente los nodos creados anteriormente por Environment Toolkit.
    for node in list(nodes):
        if node.get("etk_generated_texture", False):
            nodes.remove(node)

    principled = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    if principled is None:
        principled = nodes.new("ShaderNodeBsdfPrincipled")
        principled.location = (0, 0)

    output = next((node for node in nodes if node.type == "OUTPUT_MATERIAL"), None)
    if output is None:
        output = nodes.new("ShaderNodeOutputMaterial")
        output.location = (320, 0)
    _connect_material_socket(node_tree, principled.outputs.get("BSDF"), output.inputs.get("Surface"))

    image_nodes = {}
    x_position = -700
    y_position = 300
    for path in texture_paths:
        resolved = resolved_file_path(path)
        if not resolved or not os.path.isfile(resolved):
            continue
        kind = classify_texture_path(resolved)
        try:
            image = bpy.data.images.load(resolved, check_existing=True)
        except Exception as exc:
            print(f"[Environment Toolkit] No se pudo cargar textura {resolved}: {exc}")
            continue

        if kind in {"NORMAL", "ROUGHNESS", "METALLIC", "AO", "HEIGHT", "ALPHA"}:
            try:
                image.colorspace_settings.name = "Non-Color"
            except Exception:
                pass

        tex_node = nodes.new("ShaderNodeTexImage")
        tex_node.image = image
        tex_node.label = kind if kind != "OTHER" else os.path.basename(resolved)
        tex_node.location = (x_position, y_position)
        tex_node["etk_generated_texture"] = True
        x_position += 230
        if x_position > 700:
            x_position = -700
            y_position -= 280
        image_nodes[kind] = tex_node

    base_node = image_nodes.get("BASE_COLOR")
    ao_node = image_nodes.get("AO")
    if base_node and ao_node:
        multiply = nodes.new("ShaderNodeMixRGB")
        multiply.blend_type = "MULTIPLY"
        multiply.inputs[0].default_value = 1.0
        multiply.location = (-100, 350)
        multiply.label = "ETK · BaseColor x AO"
        multiply["etk_generated_texture"] = True
        links.new(base_node.outputs.get("Color"), multiply.inputs[1])
        links.new(ao_node.outputs.get("Color"), multiply.inputs[2])
        _connect_material_socket(node_tree, multiply.outputs.get("Color"), principled.inputs.get("Base Color"))
    elif base_node:
        _connect_material_socket(node_tree, base_node.outputs.get("Color"), principled.inputs.get("Base Color"))

    rough_node = image_nodes.get("ROUGHNESS")
    if rough_node:
        _connect_material_socket(node_tree, rough_node.outputs.get("Color"), principled.inputs.get("Roughness"))

    metal_node = image_nodes.get("METALLIC")
    if metal_node:
        _connect_material_socket(node_tree, metal_node.outputs.get("Color"), principled.inputs.get("Metallic"))

    normal_node = image_nodes.get("NORMAL")
    normal_output = None
    if normal_node:
        normal_map = nodes.new("ShaderNodeNormalMap")
        normal_map.location = (-120, -100)
        normal_map.label = "ETK · Normal Map"
        normal_map["etk_generated_texture"] = True
        links.new(normal_node.outputs.get("Color"), normal_map.inputs.get("Color"))
        normal_output = normal_map.outputs.get("Normal")

    height_node = image_nodes.get("HEIGHT")
    if height_node:
        bump = nodes.new("ShaderNodeBump")
        bump.location = (100, -180)
        bump.label = "ETK · Height / Bump"
        bump["etk_generated_texture"] = True
        links.new(height_node.outputs.get("Color"), bump.inputs.get("Height"))
        if normal_output:
            links.new(normal_output, bump.inputs.get("Normal"))
        normal_output = bump.outputs.get("Normal")

    if normal_output:
        _connect_material_socket(node_tree, normal_output, principled.inputs.get("Normal"))

    alpha_node = image_nodes.get("ALPHA")
    if alpha_node and principled.inputs.get("Alpha") is not None:
        _connect_material_socket(node_tree, alpha_node.outputs.get("Color"), principled.inputs.get("Alpha"))


def apply_textures_to_objects(objects, texture_collection):
    """Aplica las texturas a los materiales de todas las mallas de una jerarquía.

    Si un material está compartido con otros objetos, se crea una copia local antes
    de modificarlo. Así, actualizar las texturas de un recurso no altera otros assets.
    """
    paths = [entry.path for entry in texture_collection if entry.path]

    stack = list(objects)
    visited = set()
    materials_seen = set()
    applied = 0
    while stack:
        obj = stack.pop()
        if obj is None or obj.name in visited:
            continue
        visited.add(obj.name)
        stack.extend(list(obj.children))
        if obj.type != "MESH" or obj.data is None:
            continue

        if not obj.data.materials:
            material = bpy.data.materials.new(name=f"ETK_{obj.name}_Material")
            obj.data.materials.append(material)

        for slot_index in range(len(obj.data.materials)):
            material = obj.data.materials[slot_index]
            if material is None:
                continue

            # Materiales traídos desde .blend pueden estar compartidos.
            # Hacemos local la copia antes de conectar mapas específicos del asset.
            if material.users > 1:
                local_material = material.copy()
                local_material.name = f"{material.name}_ETK_{obj.name}"
                obj.data.materials[slot_index] = local_material
                material = local_material

            material_key = material.as_pointer()
            if material_key in materials_seen:
                continue
            materials_seen.add(material_key)
            apply_textures_to_material(material, paths)
            applied += 1
    return applied


def apply_item_textures_to_existing_instances(scene, item):
    """Actualiza materiales de todas las instancias colocadas de un recurso."""
    if scene is None or item is None:
        return 0

    matching_meshes = [
        obj for obj in scene.objects
        if obj.type == "MESH"
        and obj.data is not None
        and obj.get("etk_item_uid", "") == item.uid
    ]
    if not matching_meshes:
        return 0

    return apply_textures_to_objects(matching_meshes, item.texture_paths)


def create_terrain_reference(context, imported_objects, scenario_id):
    """Usa el objeto importado como Terrain o crea un Empty raíz si hay varias piezas."""
    imported_names = {obj.name for obj in imported_objects}
    top_level = [obj for obj in imported_objects if obj.parent is None or obj.parent.name not in imported_names]
    if not top_level:
        raise RuntimeError("No se encontró un objeto raíz en el modelo del Terrain.")

    if len(top_level) == 1:
        terrain = top_level[0]
        if terrain.type == "EMPTY":
            terrain.empty_display_type = "PLAIN_AXES"
            terrain.empty_display_size = 0.25
            terrain.show_name = False
    else:
        scenario_label = dict((item[0], item[1]) for item in SCENARIO_ITEMS).get(
            scenario_id, scenario_id.title()
        ).replace(" ", "_")
        terrain = bpy.data.objects.new(f"ETK_Terrain_{scenario_label}", None)
        context.collection.objects.link(terrain)
        # El Empty solo agrupa las piezas y conserva el transform de referencia.
        # Se muestran ejes discretos en vez del cubo que ocupaba espacio en pantalla.
        terrain.empty_display_type = "PLAIN_AXES"
        terrain.empty_display_size = 0.25
        terrain.show_name = False
        terrain.location = context.scene.cursor.location.copy()
        for obj in top_level:
            world_matrix = obj.matrix_world.copy()
            obj.parent = terrain
            obj.matrix_world = world_matrix

    terrain["etk_is_terrain"] = True
    terrain["etk_scenario_id"] = scenario_id
    return terrain


class ETK_OT_import_terrain(Operator):
    bl_idname = "etk.import_terrain"
    bl_label = "Importar modelo del Terrain"
    bl_description = "Importa tu propio Terrain desde un archivo .blend o .obj"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.blend;*.obj", options={"HIDDEN"})

    def invoke(self, context, event):
        if context.scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        scene = context.scene
        if scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}
        path = resolved_file_path(self.filepath)
        if not os.path.isfile(path) or os.path.splitext(path)[1].lower() not in MODEL_EXTENSIONS:
            self.report({"ERROR"}, "Selecciona un archivo .blend o .obj válido.")
            return {"CANCELLED"}

        imported = []
        try:
            imported = import_model_objects(context, path)
            terrain = create_terrain_reference(context, imported, scene.etk_scenario)
        except Exception as exc:
            remove_objects(imported)
            self.report({"ERROR"}, f"No se pudo importar el Terrain: {exc}")
            return {"CANCELLED"}

        settings = get_scenario_settings(scene, scene.etk_scenario, create=True)
        previous_terrain = settings.terrain_object
        if previous_terrain is not None and previous_terrain != terrain:
            try:
                previous_terrain.hide_set(True)
            except RuntimeError:
                pass
        settings.terrain_object = terrain
        settings.terrain_model_path = path
        # Si el usuario preparó las texturas antes de importar el modelo,
        # se aplican automáticamente en cuanto el Terrain entra en la escena.
        if settings.terrain_texture_paths:
            apply_textures_to_objects([terrain], settings.terrain_texture_paths)
        update_terrain_visibility(scene, scene.etk_scenario)
        self.report({"INFO"}, f"Terrain '{terrain.name}' importado. Las texturas preparadas se han aplicado si existían.")
        return {"FINISHED"}


class ETK_OT_select_terrain_textures(Operator):
    bl_idname = "etk.select_terrain_textures"
    bl_label = "Seleccionar texturas del Terrain"
    bl_description = "Selecciona una o varias texturas para el Terrain del escenario"

    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN"})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filter_glob: StringProperty(
        default="*.png;*.jpg;*.jpeg;*.webp;*.tif;*.tiff;*.bmp;*.exr;*.tga",
        options={"HIDDEN"},
    )

    def invoke(self, context, event):
        scene = context.scene
        if scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}
        # Las texturas se pueden seleccionar antes o después de importar el Terrain.
        # Si todavía no hay modelo asignado, quedan preparadas en la configuración.
        get_scenario_settings(scene, scene.etk_scenario, create=True)
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        scene = context.scene
        if scene.etk_scenario == "NONE":
            self.report({"ERROR"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}
        settings = get_scenario_settings(scene, scene.etk_scenario, create=True)
        terrain = settings.terrain_object

        selected = [os.path.join(self.directory, entry.name) for entry in self.files]
        if not selected and self.filepath:
            selected = [self.filepath]

        valid_paths = []
        for path in selected:
            path = resolved_file_path(path)
            if os.path.isfile(path) and os.path.splitext(path)[1].lower() in IMAGE_EXTENSIONS | {".exr", ".tga"}:
                if path not in valid_paths:
                    valid_paths.append(path)

        if not valid_paths:
            self.report({"WARNING"}, "No se seleccionaron texturas válidas.")
            return {"CANCELLED"}

        settings.terrain_texture_paths.clear()
        for path in valid_paths:
            texture = settings.terrain_texture_paths.add()
            texture.path = path

        if terrain is not None:
            apply_textures_to_objects([terrain], settings.terrain_texture_paths)
            message = f"Se asignaron {len(valid_paths)} textura(s) al Terrain."
        else:
            message = f"Se guardaron {len(valid_paths)} textura(s); se aplicarán al importar el Terrain."
        self.report({"INFO"}, message)
        return {"FINISHED"}


class ETK_OT_remove_terrain_texture(Operator):
    bl_idname = "etk.remove_terrain_texture"
    bl_label = "Quitar textura del Terrain"

    texture_index: IntProperty(options={"HIDDEN"}, min=0)

    def execute(self, context):
        settings = get_scenario_settings(context.scene, context.scene.etk_scenario, create=False)
        if settings is None or self.texture_index >= len(settings.terrain_texture_paths):
            self.report({"WARNING"}, "No se encontró la textura.")
            return {"CANCELLED"}
        settings.terrain_texture_paths.remove(self.texture_index)
        if settings.terrain_object is not None:
            apply_textures_to_objects([settings.terrain_object], settings.terrain_texture_paths)
        return {"FINISHED"}


class ETK_OT_open_terrain_details_popup(Operator):
    """Abre la ficha del Terrain: objeto, modelo, imagen y texturas."""
    bl_idname = "etk.open_terrain_details_popup"
    bl_label = "Configurar Terrain"
    bl_description = "Seleccionar o importar el Terrain y configurar su imagen y texturas"
    bl_options = {"REGISTER", "UNDO"}

    terrain_object_name: StringProperty(name="Objeto existente", default="")
    terrain_model_path: StringProperty(name="Modelo Terrain (.blend / .obj)", subtype="FILE_PATH")
    terrain_image_path: StringProperty(name="Imagen representativa", subtype="FILE_PATH")
    import_from_file: BoolProperty(
        name="Importar/reemplazar desde el archivo",
        description="Si está activado, importa el modelo indicado al aceptar",
        default=False,
    )

    def invoke(self, context, event):
        scene = context.scene
        if scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}

        settings = get_scenario_settings(scene, scene.etk_scenario, create=True)
        self.terrain_object_name = settings.terrain_object.name if settings.terrain_object else ""
        self.terrain_model_path = settings.terrain_model_path
        self.terrain_image_path = settings.terrain_image_path
        self.import_from_file = False
        return context.window_manager.invoke_props_dialog(self, width=640)

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        settings = get_scenario_settings(scene, scene.etk_scenario, create=True)

        layout.label(text="Terrain del escenario", icon="MESH_PLANE")
        layout.prop_search(self, "terrain_object_name", bpy.data, "objects", text="Objeto existente")
        layout.prop(self, "terrain_model_path")
        layout.prop(self, "terrain_image_path")
        layout.prop(self, "import_from_file")

        if self.import_from_file and not self.terrain_model_path:
            warning = layout.row()
            warning.alert = True
            warning.label(text="Selecciona un archivo .blend o .obj para importar.", icon="ERROR")

        layout.separator()
        texture_box = layout.box()
        header = texture_box.row(align=True)
        header.label(text=f"Texturas ({len(settings.terrain_texture_paths)})", icon="TEXTURE")
        header.operator_context = "INVOKE_DEFAULT"
        add_textures = header.operator(
            "etk.select_terrain_textures",
            text="Añadir texturas",
            icon="ADD",
        )

        if settings.terrain_texture_paths:
            for index, texture in enumerate(settings.terrain_texture_paths):
                row = texture_box.row(align=True)
                row.label(text=os.path.basename(texture.path), icon="IMAGE_DATA")
                remove = row.operator("etk.remove_terrain_texture", text="", icon="X")
                remove.texture_index = index
        else:
            texture_box.label(text="No hay texturas preparadas.", icon="INFO")

        layout.separator()
        layout.label(
            text="Si importas un archivo, las texturas preparadas se aplicarán al Terrain.",
            icon="INFO",
        )
        layout.label(
            text="El origen del objeto Terrain define el centro del escenario.",
            icon="ORIENTATION_GLOBAL",
        )

    def execute(self, context):
        scene = context.scene
        if scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}

        settings = get_scenario_settings(scene, scene.etk_scenario, create=True)
        image_path = resolved_file_path(self.terrain_image_path)
        if image_path:
            if not os.path.isfile(image_path) or os.path.splitext(image_path)[1].lower() not in IMAGE_EXTENSIONS:
                self.report({"ERROR"}, "La imagen del Terrain no existe o tiene un formato no compatible.")
                return {"CANCELLED"}

        if self.import_from_file:
            model_path = resolved_file_path(self.terrain_model_path)
            if not model_path or not os.path.isfile(model_path) or os.path.splitext(model_path)[1].lower() not in MODEL_EXTENSIONS:
                self.report({"ERROR"}, "Selecciona un archivo .blend o .obj válido para el Terrain.")
                return {"CANCELLED"}

            imported = []
            try:
                imported = import_model_objects(context, model_path)
                terrain = create_terrain_reference(context, imported, scene.etk_scenario)
            except Exception as exc:
                remove_objects(imported)
                self.report({"ERROR"}, f"No se pudo importar el Terrain: {exc}")
                return {"CANCELLED"}

            previous_terrain = settings.terrain_object
            if previous_terrain is not None and previous_terrain != terrain:
                try:
                    previous_terrain.hide_set(True)
                except RuntimeError:
                    pass
            settings.terrain_object = terrain
            settings.terrain_model_path = model_path
        else:
            selected_object = bpy.data.objects.get(self.terrain_object_name) if self.terrain_object_name else None
            if self.terrain_object_name and selected_object is None:
                self.report({"ERROR"}, "No se encuentra el objeto Terrain seleccionado.")
                return {"CANCELLED"}
            if selected_object is not None and selected_object.name not in scene.objects:
                self.report({"ERROR"}, "El objeto Terrain debe pertenecer a la escena actual.")
                return {"CANCELLED"}

            previous_terrain = settings.terrain_object
            settings.terrain_object = selected_object
            if selected_object is None or selected_object != previous_terrain:
                settings.terrain_model_path = ""

        settings.terrain_image_path = image_path
        if settings.terrain_object is not None and settings.terrain_texture_paths:
            apply_textures_to_objects([settings.terrain_object], settings.terrain_texture_paths)

        update_terrain_visibility(scene, scene.etk_scenario)
        self.report({"INFO"}, "Configuración del Terrain actualizada.")
        return {"FINISHED"}


def create_asset_root(context, item, imported_objects):
    """Agrupa las piezas del modelo para contar una colocación como un recurso."""
    scene = context.scene
    cursor = scene.cursor.location.copy()
    imported_names = {obj.name for obj in imported_objects}

    # Calcula el centro o la base del volumen del modelo en coordenadas mundiales.
    points = []
    for obj in imported_objects:
        if obj.type != "EMPTY":
            try:
                for corner in obj.bound_box:
                    points.append(obj.matrix_world @ Vector(corner))
            except Exception:
                pass

    if points:
        min_x = min(point.x for point in points)
        max_x = max(point.x for point in points)
        min_y = min(point.y for point in points)
        max_y = max(point.y for point in points)
        min_z = min(point.z for point in points)
        max_z = max(point.z for point in points)

        if item.align_to_ground:
            anchor = Vector(((min_x + max_x) * 0.5, (min_y + max_y) * 0.5, min_z))
        else:
            anchor = Vector(((min_x + max_x) * 0.5, (min_y + max_y) * 0.5, (min_z + max_z) * 0.5))
    else:
        anchor = sum((obj.matrix_world.translation for obj in imported_objects), Vector((0.0, 0.0, 0.0))) / len(imported_objects)

    offset = cursor - anchor

    # Desplaza solo los objetos raíz de la importación para conservar jerarquías internas.
    top_level = [obj for obj in imported_objects if obj.parent is None or obj.parent.name not in imported_names]
    for obj in top_level:
        world_matrix = obj.matrix_world.copy()
        world_matrix.translation += offset
        obj.matrix_world = world_matrix

    root = bpy.data.objects.new(f"ETK_{item.name}", None)
    context.collection.objects.link(root)
    root.empty_display_type = "PLAIN_AXES"
    root.empty_display_size = 0.35
    root.location = cursor

    # Se conservan las transformaciones mundiales al parentar.
    for obj in top_level:
        world_matrix = obj.matrix_world.copy()
        obj.parent = root
        obj.matrix_world = world_matrix

    root.scale = (item.scale_factor, item.scale_factor, item.scale_factor)
    instance_uid = make_uid()
    root["etk_is_asset_root"] = True
    root["etk_item_uid"] = item.uid
    root["etk_instance_uid"] = instance_uid
    root["etk_pending"] = True
    root["etk_item_name"] = item.name

    # Marca también las piezas: si se elimina el Empty raíz, el contador puede
    # seguir detectando la instancia mientras quede geometría en la escena.
    for imported_obj in imported_objects:
        imported_obj["etk_item_uid"] = item.uid
        imported_obj["etk_instance_uid"] = instance_uid
        imported_obj["etk_pending"] = True

    # Selecciona el contenedor para que el usuario identifique el recurso activo.
    for obj in context.selected_objects:
        obj.select_set(False)
    root.select_set(True)
    context.view_layer.objects.active = root

    return root


def delete_asset_root(root):
    if root is None:
        return

    descendants = []

    def collect_children(parent):
        for child in list(parent.children):
            collect_children(child)
            descendants.append(child)

    collect_children(root)
    remove_objects(descendants)
    remove_objects([root])


# ============================================================================
# 8. OPERADOR MODAL: COLOCAR UN ELEMENTO DEL INVENTARIO
# ============================================================================


class ETK_OT_place_inventory_item(Operator):
    bl_idname = "etk.place_inventory_item"
    bl_label = "Colocar objeto"
    bl_options = {"REGISTER", "UNDO"}

    item_uid: StringProperty(options={"HIDDEN"})

    @classmethod
    def description(cls, context, properties):
        item = find_item(context.scene, properties.item_uid) if context.scene else None
        if item is None:
            return "Importa y coloca este recurso en la escena."
        return (
            f"{item.name}\n"
            f"Tipo: {item.category}\n"
            f"{item.description}\n"
            f"Mínimo recomendado: {item.min_count}\n"
            f"Máximo permitido: {item.max_count}"
        )

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D"

    def invoke(self, context, event):
        item = find_item(context.scene, self.item_uid)
        if item is None:
            self.report({"ERROR"}, "No se encuentra el elemento del inventario.")
            return {"CANCELLED"}

        if not item.model_path or not item.image_path:
            self.report({"WARNING"}, "Primero asigna un modelo y una imagen al elemento.")
            return {"CANCELLED"}

        valid, message = validate_model_and_image(item.model_path, item.image_path)
        if not valid:
            self.report({"ERROR"}, message)
            return {"CANCELLED"}

        current_count = count_placed_items(context.scene, item.uid)
        if current_count >= item.max_count:
            self.report({"WARNING"}, f"Has alcanzado el máximo de {item.name} ({item.max_count}).")
            return {"CANCELLED"}

        window_region = next((region for region in context.area.regions if region.type == "WINDOW"), None)
        if window_region is None or context.space_data.region_3d is None:
            self.report({"ERROR"}, "No se ha podido encontrar la región 3D del viewport.")
            return {"CANCELLED"}

        imported_objects = []
        try:
            imported_objects = import_model_objects(context, item.model_path)
            if item.texture_paths:
                apply_textures_to_objects(imported_objects, item.texture_paths)
            self._root = create_asset_root(context, item, imported_objects)
        except Exception as exc:
            remove_objects(imported_objects)
            self.report({"ERROR"}, f"No se pudo importar el recurso: {exc}")
            return {"CANCELLED"}

        self._region = window_region
        self._region_3d = context.space_data.region_3d
        self._root_name = self._root.name
        self._last_location = self._root.location.copy()

        context.window_manager.modal_handler_add(self)
        self.report({"INFO"}, "Mueve el ratón por el viewport. Clic izquierdo confirma; ESC cancela.")
        return {"RUNNING_MODAL"}

    def update_preview_location(self, event):
        x = event.mouse_x - self._region.x
        y = event.mouse_y - self._region.y

        if x < 0 or y < 0 or x >= self._region.width or y >= self._region.height:
            return

        coord = (x, y)
        ray_origin = view3d_utils.region_2d_to_origin_3d(self._region, self._region_3d, coord)
        ray_direction = view3d_utils.region_2d_to_vector_3d(self._region, self._region_3d, coord)

        # Primera versión: la colocación se calcula sobre el plano horizontal Z=0.
        hit = intersect_line_plane(
            ray_origin,
            ray_origin + ray_direction * 10000.0,
            Vector((0.0, 0.0, 0.0)),
            Vector((0.0, 0.0, 1.0)),
        )

        if hit is not None:
            root = bpy.data.objects.get(self._root_name)
            if root is not None:
                root.location = hit
                self._last_location = hit.copy()

    def modal(self, context, event):
        root = bpy.data.objects.get(self._root_name)
        if root is None:
            return {"CANCELLED"}

        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            delete_asset_root(root)
            self.report({"INFO"}, "Colocación cancelada.")
            return {"CANCELLED"}

        if event.type == "MOUSEMOVE":
            self.update_preview_location(event)
            return {"RUNNING_MODAL"}

        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            self.update_preview_location(event)
            root = bpy.data.objects.get(self._root_name)
            item = find_item(context.scene, self.item_uid)
            if item is None:
                delete_asset_root(root)
                self.report({"WARNING"}, "El recurso del inventario ya no existe.")
                return {"CANCELLED"}

            # La previsualización ya reserva una unidad. Si el máximo cambió
            # mientras el operador estaba activo, se cancela en vez de excederlo.
            if count_placed_items(context.scene, item.uid) > item.max_count:
                delete_asset_root(root)
                self.report({"WARNING"}, f"Se ha alcanzado el máximo de {item.name}.")
                return {"CANCELLED"}

            if root is not None:
                instance_uid = root.get("etk_instance_uid", "")
                for obj in context.scene.objects:
                    if instance_uid and obj.get("etk_instance_uid", "") == instance_uid:
                        obj["etk_pending"] = False
                root["etk_pending"] = False
                root["etk_is_asset_root"] = True
            self.report({"INFO"}, "Objeto colocado en la escena.")
            return {"FINISHED"}

        return {"RUNNING_MODAL"}


# ============================================================================
# 9. FUNCIONES Y OPERADOR: MOVER AL CENTRO DEL TERRAIN DEL ESCENARIO
# ============================================================================

def find_asset_container(obj):
    """Si el objeto pertenece a un recurso importado, devuelve su Empty raíz."""
    current = obj
    while current is not None:
        if current.get("etk_is_asset_root", False):
            return current
        current = current.parent
    return obj


def mesh_descendants(container):
    """Devuelve la malla del contenedor y las mallas descendientes."""
    result = []
    stack = [container]
    while stack:
        current = stack.pop()
        if current.type == "MESH":
            result.append(current)
        stack.extend(list(current.children))
    return result


class ETK_OT_move_object_to_terrain_origin(Operator):
    bl_idname = "etk.move_object_to_terrain_origin"
    bl_label = "Mover al centro del escenario"
    bl_description = "Mueve el vértice del recurso más cercano al origen del Terrain del escenario"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.scene.etk_scenario != "NONE" and context.active_object is not None

    def execute(self, context):
        scene = context.scene
        active_obj = context.active_object

        if scene.etk_scenario == "NONE":
            self.report({"WARNING"}, "Selecciona primero un escenario.")
            return {"CANCELLED"}

        settings = get_scenario_settings(scene, scene.etk_scenario, create=True)
        terrain = settings.terrain_object
        if terrain is None or terrain.name not in scene.objects:
            self.report({"WARNING"}, "No hay Terrain asignado. Importa uno o selecciona un objeto en el panel.")
            return {"CANCELLED"}

        if terrain == active_obj:
            self.report({"WARNING"}, "El Terrain no puede ser el objeto que se mueve.")
            return {"CANCELLED"}

        # Si se selecciona una pieza de un recurso importado, se mueve el Empty raíz
        # para conservar la posición relativa de todas sus piezas.
        container = find_asset_container(active_obj)
        meshes = mesh_descendants(container)

        if not meshes:
            self.report({"WARNING"}, "El objeto seleccionado no contiene ninguna malla.")
            return {"CANCELLED"}

        # El origen local (0,0,0) del Terrain transformado a mundo es el centro
        # de referencia del escenario. Se respeta la posición mundial del Terrain.
        terrain_origin_world = terrain.matrix_world @ Vector((0.0, 0.0, 0.0))

        closest_vertex_world = None
        closest_distance_squared = float("inf")

        # Busca el vértice de todas las mallas del recurso que esté más cerca
        # del origen del Terrain, usando coordenadas mundiales.
        for mesh_obj in meshes:
            for vertex in mesh_obj.data.vertices:
                world_position = mesh_obj.matrix_world @ vertex.co
                distance_squared = (world_position - terrain_origin_world).length_squared
                if distance_squared < closest_distance_squared:
                    closest_distance_squared = distance_squared
                    closest_vertex_world = world_position

        if closest_vertex_world is None:
            self.report({"WARNING"}, "No se encontraron vértices en el recurso seleccionado.")
            return {"CANCELLED"}

        translation = terrain_origin_world - closest_vertex_world
        world_matrix = container.matrix_world.copy()
        world_matrix.translation += translation
        container.matrix_world = world_matrix

        self.report({"INFO"}, f"Objeto movido al origen del Terrain '{terrain.name}'.")
        return {"FINISHED"}


# ============================================================================
# 9B. OPERADOR MODAL: CAPTURAR LA TECLA DEL ATAJO
# ============================================================================


def shortcut_label(scene):
    key = scene.etk_center_shortcut_key
    key_names = {
        "ZERO": "0", "ONE": "1", "TWO": "2", "THREE": "3", "FOUR": "4",
        "FIVE": "5", "SIX": "6", "SEVEN": "7", "EIGHT": "8", "NINE": "9",
        "PAGE_UP": "Re Pág", "PAGE_DOWN": "Av Pág",
        "UP_ARROW": "↑", "DOWN_ARROW": "↓", "LEFT_ARROW": "←", "RIGHT_ARROW": "→",
    }
    parts = []
    if scene.etk_center_shortcut_ctrl:
        parts.append("Ctrl")
    if scene.etk_center_shortcut_shift:
        parts.append("Shift")
    if scene.etk_center_shortcut_alt:
        parts.append("Alt")
    parts.append(key_names.get(key, key))
    return " + ".join(parts)


def unregister_center_shortcut():
    for keymap, keymap_item in list(_ADDON_KEYMAPS):
        try:
            keymap.keymap_items.remove(keymap_item)
        except (ReferenceError, RuntimeError):
            pass
    _ADDON_KEYMAPS.clear()


def register_center_shortcut(scene=None):
    """Registra el atajo configurado en la keymap del Viewport 3D."""
    unregister_center_shortcut()

    if scene is None:
        scene = bpy.context.scene
    window_manager = bpy.context.window_manager
    if scene is None or window_manager is None:
        return

    keyconfig = window_manager.keyconfigs.addon
    if keyconfig is None:
        return

    key = scene.etk_center_shortcut_key
    if key not in SHORTCUT_KEY_TYPES:
        return

    keymap = keyconfig.keymaps.new(name="3D View", space_type="VIEW_3D")
    keymap_item = keymap.keymap_items.new(
        "etk.move_object_to_terrain_origin",
        type=key,
        value="PRESS",
        ctrl=scene.etk_center_shortcut_ctrl,
        shift=scene.etk_center_shortcut_shift,
        alt=scene.etk_center_shortcut_alt,
    )
    _ADDON_KEYMAPS.append((keymap, keymap_item))


def on_center_shortcut_changed(scene, context):
    register_center_shortcut(scene)


class ETK_OT_capture_center_shortcut(Operator):
    bl_idname = "etk.capture_center_shortcut"
    bl_label = "Editar atajo"
    bl_description = "Pulsa la tecla o combinación que quieres usar para centrar el objeto en el Terrain"

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D"

    def invoke(self, context, event):
        context.window_manager.modal_handler_add(self)
        self.report({"INFO"}, "Pulsa la nueva tecla o combinación. ESC cancela.")
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type == "ESC" and event.value == "PRESS":
            self.report({"INFO"}, "Cambio de atajo cancelado.")
            return {"CANCELLED"}

        # Espera a que se pulse una tecla real; ignora movimiento de ratón
        # y pulsaciones individuales de modificadores.
        if event.value != "PRESS":
            return {"RUNNING_MODAL"}

        if event.type in {"LEFT_CTRL", "RIGHT_CTRL", "LEFT_SHIFT", "RIGHT_SHIFT", "LEFT_ALT", "RIGHT_ALT"}:
            return {"RUNNING_MODAL"}

        if event.type not in SHORTCUT_KEY_TYPES:
            self.report({"WARNING"}, "Esa tecla no está admitida. Prueba con una letra, número o tecla de función.")
            return {"RUNNING_MODAL"}

        scene = context.scene
        scene.etk_center_shortcut_key = event.type
        scene.etk_center_shortcut_ctrl = event.ctrl
        scene.etk_center_shortcut_shift = event.shift
        scene.etk_center_shortcut_alt = event.alt
        register_center_shortcut(scene)

        self.report({"INFO"}, f"Nuevo atajo: {shortcut_label(scene)}")
        return {"FINISHED"}


@persistent
def etk_load_post(_unused):
    """Restaura la keymap y limpia Terrains vacíos heredados al abrir un .blend."""
    scene = bpy.context.scene
    if scene is not None:
        cleanup_legacy_terrain_anchors(scene)
        update_terrain_visibility(scene, scene.etk_scenario)
    register_center_shortcut(scene)


@persistent
def etk_depsgraph_update_post(_scene, _depsgraph):
    """Fuerza el repintado del panel cuando cambia la escena (incluido borrar objetos)."""
    try:
        window_manager = bpy.context.window_manager
        if window_manager is None:
            return
        for window in window_manager.windows:
            screen = window.screen
            if screen is None:
                continue
            for area in screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()
    except (ReferenceError, RuntimeError):
        pass


# ============================================================================
# 10. OPERADOR: ELIMINAR UNA FILA DEL INVENTARIO
# ============================================================================


class ETK_OT_remove_inventory_item(Operator):
    bl_idname = "etk.remove_inventory_item"
    bl_label = "Eliminar del inventario"
    bl_options = {"REGISTER", "UNDO"}

    item_uid: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        items = context.scene.etk_items
        for index, item in enumerate(items):
            if item.uid == self.item_uid:
                name = item.name
                items.remove(index)
                self.report({"INFO"}, f"'{name}' eliminado del inventario. Los modelos ya colocados no se borran.")
                return {"FINISHED"}

        self.report({"WARNING"}, "No se encontró el elemento.")
        return {"CANCELLED"}


# ============================================================================
# 11. FUNCIONES DE INTERFAZ Y VENTANAS EMERGENTES
# ============================================================================


def filtered_inventory_items(scene, query=""):
    """Devuelve los recursos del escenario actual que coinciden con la búsqueda."""
    items = items_for_current_scenario(scene)
    query = query.strip().lower()
    if not query:
        return items

    return [
        item for item in items
        if query in item.name.lower()
        or query in item.category.lower()
        or query in item.description.lower()
    ]


def draw_inventory_grid(layout, scene, items, columns=3, image_scale=5.0):
    """Dibuja el catálogo ampliado en una cuadrícula para la ventana Buscar."""
    grid = layout.grid_flow(
        row_major=True,
        columns=columns,
        even_columns=True,
        even_rows=False,
        align=True,
    )

    for item in items:
        current_count = count_placed_items(scene, item.uid)
        reached_max = current_count >= item.max_count
        invalid_limits = item.max_count < item.min_count

        tile = grid.box()
        tile.alert = reached_max or invalid_limits

        image_icon = get_image_icon(item.image_path)
        image_row = tile.row()
        image_row.alignment = "CENTER"
        image_row.operator_context = "INVOKE_DEFAULT"
        image_row.scale_y = image_scale

        if image_icon and item.model_path and item.image_path:
            image_row.enabled = not reached_max and not invalid_limits
            image_button = image_row.operator(
                "etk.place_inventory_item",
                text="",
                icon_value=image_icon,
            )
            image_button.item_uid = item.uid
        elif image_icon:
            image_row.template_icon(icon_value=image_icon, scale=image_scale)
        else:
            image_row.label(text="Sin imagen", icon="IMAGE_DATA")

        name_row = tile.row()
        name_row.alignment = "CENTER"
        name_row.label(text=item.name, icon="MESH_CUBE")

        category_row = tile.row()
        category_row.alignment = "CENTER"
        category_row.label(text=item.category)

        count_row = tile.row()
        count_row.alignment = "LEFT"
        count_row.alert = reached_max
        count_row.label(text=f"En escena: {current_count} / {item.max_count}")

        limits_row = tile.row(align=True)
        limits_row.prop(item, "min_count", text="Mín.")
        limits_row.prop(item, "max_count", text="Máx.")

        if invalid_limits:
            warning = tile.row()
            warning.alert = True
            warning.label(text="Máx. menor que mín.", icon="ERROR")
        elif reached_max:
            warning = tile.row()
            warning.alert = True
            warning.label(text="Máximo alcanzado", icon="ERROR")

        actions = tile.row(align=True)
        actions.operator_context = "INVOKE_DEFAULT"
        details_button = actions.operator(
            "etk.open_item_details_popup",
            text="",
            icon="COLLAPSEMENU",
        )
        details_button.item_uid = item.uid
        if not (item.model_path and item.image_path):
            assign = actions.operator(
                "etk.assign_inventory_files",
                text="Asignar modelo e imagen",
                icon="FILE_FOLDER",
            )
            assign.item_uid = item.uid
        elif not image_icon:
            place_row = actions.row(align=True)
            place_row.enabled = not reached_max and not invalid_limits
            place = place_row.operator(
                "etk.place_inventory_item",
                text="Colocar",
                icon="OUTLINER_OB_MESH",
            )
            place.item_uid = item.uid

        remove = actions.operator(
            "etk.remove_inventory_item",
            text="",
            icon="X",
        )
        remove.item_uid = item.uid


def draw_inventory_list(layout, scene, items):
    """Dibuja el inventario en una columna y reserva ancho fijo para las miniaturas."""
    for item in items:
        current_count = count_placed_items(scene, item.uid)
        reached_max = current_count >= item.max_count
        invalid_limits = item.max_count < item.min_count
        image_icon = get_image_icon(item.image_path)
        has_model_and_image = bool(item.model_path and item.image_path and image_icon)

        card = layout.box()
        card.alert = reached_max or invalid_limits
        content = card.row(align=True)

        # ui_units_x reserva un ancho fijo para la imagen. El texto se adapta
        # al espacio restante, en vez de reducir primero la miniatura.
        image_column = content.column(align=True)
        image_column.ui_units_x = 8.0
        preview_box = image_column.box()
        preview_row = preview_box.row(align=True)
        preview_row.alignment = "CENTER"
        if image_icon:
            preview_row.template_icon(icon_value=image_icon, scale=8.0)
        else:
            placeholder = preview_row.row()
            placeholder.alignment = "CENTER"
            placeholder.label(text="Sin imagen", icon="IMAGE_DATA")

        count_row = image_column.row(align=True)
        count_row.alignment = "LEFT"
        count_row.alert = reached_max
        count_row.label(text=str(current_count), icon="OBJECT_DATA")

        image_actions = image_column.row(align=True)
        image_actions.operator_context = "INVOKE_DEFAULT"
        if item.model_path and item.image_path:
            place_row = image_actions.row(align=True)
            place_row.enabled = not reached_max and not invalid_limits
            place = place_row.operator(
                "etk.place_inventory_item",
                text="Colocar",
                icon="OUTLINER_OB_MESH",
            )
            place.item_uid = item.uid
        else:
            assign = image_actions.operator(
                "etk.assign_inventory_files",
                text="Asignar",
                icon="FILE_FOLDER",
            )
            assign.item_uid = item.uid

        # El contenido textual ocupa el espacio sobrante; la miniatura mantiene
        # su ancho incluso al estrechar el panel lateral.
        details = content.column(align=True)
        details.label(text=item.name, icon="MESH_CUBE")
        details.label(text=f"Mínimo: {item.min_count}")
        details.label(text=f"Máximo: {item.max_count}")

        if invalid_limits:
            warning = details.row()
            warning.alert = True
            warning.label(text="Máximo menor que mínimo", icon="ERROR")
        elif reached_max:
            warning = details.row()
            warning.alert = True
            warning.label(text="Máximo alcanzado", icon="ERROR")

        # Menú de tres rayas a la derecha.
        menu_column = content.column(align=True)
        menu_column.ui_units_x = 1.4
        menu_column.operator_context = "INVOKE_DEFAULT"
        menu_button = menu_column.operator(
            "etk.open_item_details_popup",
            text="",
            icon="COLLAPSEMENU",
        )
        menu_button.item_uid = item.uid



class ETK_OT_open_missing_items_popup(Operator):
    """Muestra qué recursos faltan para alcanzar los mínimos del escenario."""
    bl_idname = "etk.open_missing_items_popup"
    bl_label = "Elementos pendientes"
    bl_description = "Consultar los recursos que faltan para cumplir los mínimos"

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        layout = self.layout
        missing = get_missing_requirements(context.scene)

        if not missing:
            layout.label(text="Todos los mínimos del escenario están cubiertos.", icon="CHECKMARK")
            return

        layout.label(text="Elementos que faltan para alcanzar los mínimos:", icon="INFO")
        for item, current, deficit in missing:
            row = layout.row(align=True)
            row.alert = True
            row.label(text=item.name, icon="MESH_CUBE")
            row.label(text=f"Faltan {deficit}  ({current}/{item.min_count})")

    def execute(self, context):
        return {"FINISHED"}


class ETK_OT_open_search_popup(Operator):
    """Abre el catálogo completo del escenario en una ventana amplia."""
    bl_idname = "etk.open_search_popup"
    bl_label = "Buscar recursos"
    bl_description = "Abre el inventario completo del escenario en una ventana ampliada"

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.scene.etk_scenario != "NONE"

    def invoke(self, context, event):
        # Al abrir la ventana se muestra toda la lista; el buscador la filtra.
        context.scene.etk_search = ""
        return context.window_manager.invoke_popup(self, width=980)

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        scenario_name = dict(
            (item[0], item[1]) for item in SCENARIO_ITEMS
        ).get(scene.etk_scenario, "Escenario")

        layout.label(text=f"Inventario completo · {scenario_name}", icon="OUTLINER_COLLECTION")
        layout.prop(scene, "etk_search", text="Buscar", icon="VIEWZOOM")

        header = layout.row(align=True)
        header.label(text="Todos los objetos disponibles para este escenario")
        header.operator(
            "etk.add_inventory_item",
            text="Añadir objeto",
            icon="ADD",
        )
        layout.separator()

        results = filtered_inventory_items(scene, scene.etk_search)
        layout.label(text=f"Objetos: {len(results)}", icon="OBJECT_DATA")

        if not results:
            layout.label(text="No se encontraron objetos con esa búsqueda.", icon="INFO")
            return

        # Catálogo ampliado: muestra todos los objetos aunque no se haya escrito
        # nada en el buscador. Tres columnas para aprovechar la ventana grande.
        draw_inventory_grid(layout, scene, results, columns=3, image_scale=5.0)

    def execute(self, context):
        return {"FINISHED"}


class ETK_OT_open_tools_popup(Operator):
    """Abre las herramientas en una ventana emergente independiente."""
    bl_idname = "etk.open_tools_popup"
    bl_label = "Herramientas"
    bl_description = "Abre las herramientas adicionales de Environment Toolkit"

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.scene.etk_scenario != "NONE"

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=410)

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        layout.label(text="Herramientas del escenario", icon="TOOL_SETTINGS")
        layout.separator()

        move_box = layout.box()
        move_box.label(text="Centrar objeto respecto al Terrain")
        move_box.operator(
            "etk.move_object_to_terrain_origin",
            text="Mover al centro del escenario",
            icon="PIVOT_CURSOR",
        )

        shortcut_box = layout.box()
        shortcut_box.label(text="Atajo de teclado")
        shortcut_row = shortcut_box.row(align=True)
        shortcut_row.label(text=shortcut_label(scene), icon="KEYINGSET")
        shortcut_row.operator(
            "etk.capture_center_shortcut",
            text="Editar",
            icon="PREFERENCES",
        )
        shortcut_box.label(
            text="Selecciona un objeto y usa este atajo para centrarlo.",
            icon="INFO",
        )

    def execute(self, context):
        return {"FINISHED"}


# ============================================================================
# 12. PANEL PRINCIPAL
# ============================================================================


class VIEW3D_PT_environment_toolkit(Panel):
    bl_label = "Environment Toolkit"
    bl_idname = "VIEW3D_PT_environment_toolkit"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Environment"

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        # Primera pantalla: selección obligatoria del escenario.
        layout.label(text="Configuración del entorno", icon="WORLD")
        layout.prop(scene, "etk_scenario", text="Escenario")

        if scene.etk_scenario == "NONE":
            box = layout.box()
            box.label(text="Selecciona primero un escenario.", icon="INFO")
            box.label(text="Después aparecerán sus objetos y herramientas.")
            return

        ensure_scenario_profile(scene, scene.etk_scenario)
        get_scenario_settings(scene, scene.etk_scenario, create=True)
        update_terrain_visibility(scene, scene.etk_scenario)

        scenario_name = dict(
            (item[0], item[1]) for item in SCENARIO_ITEMS
        ).get(scene.etk_scenario, "Escenario")
        scenario_settings = get_scenario_settings(scene, scene.etk_scenario, create=True)

        # Terrain opcional, presentado como una tarjeta similar a los recursos.
        # No se crea ni se asigna ningún Terrain automáticamente.
        terrain_box = layout.box()
        terrain_row = terrain_box.row(align=True)
        terrain_image_column = terrain_row.column(align=True)
        terrain_image_column.ui_units_x = 5.0
        terrain_icon = get_image_icon(scenario_settings.terrain_image_path)
        terrain_preview = terrain_image_column.row(align=True)
        terrain_preview.alignment = "CENTER"
        if terrain_icon:
            terrain_preview.template_icon(icon_value=terrain_icon, scale=5.0)
        else:
            terrain_preview.label(text="Sin imagen", icon="MESH_PLANE")

        terrain_details = terrain_row.column(align=True)
        terrain_details.label(text="Terrain", icon="MESH_PLANE")
        terrain_obj = scenario_settings.terrain_object
        if terrain_obj is not None:
            terrain_details.label(text=terrain_obj.name)
            terrain_position = terrain_obj.matrix_world.translation
            terrain_details.label(
                text=f"Centro: {terrain_position.x:.1f}, {terrain_position.y:.1f}, {terrain_position.z:.1f}",
                icon="ORIENTATION_GLOBAL",
            )
        else:
            terrain_details.label(text="Sin asignar")
        terrain_details.label(
            text=f"Texturas: {len(scenario_settings.terrain_texture_paths)}",
            icon="TEXTURE",
        )

        terrain_menu = terrain_row.column(align=True)
        terrain_menu.ui_units_x = 1.4
        terrain_menu.operator_context = "INVOKE_DEFAULT"
        terrain_button = terrain_menu.operator(
            "etk.open_terrain_details_popup",
            text="",
            icon="COLLAPSEMENU",
        )

        layout.separator()
        layout.label(text=f"Inventario: {scenario_name}", icon="OUTLINER_COLLECTION")
        layout.operator_context = "INVOKE_DEFAULT"
        layout.operator(
            "etk.add_inventory_item",
            text="Añadir objeto personalizado",
            icon="ADD",
        )

        # El inventario principal se muestra en una única columna vertical.
        # Cada escenario parte de cuatro objetos predeterminados.
        current_items = items_for_current_scenario(scene)
        if not current_items:
            layout.label(text="Todavía no hay elementos en este inventario.", icon="INFO")
        else:
            draw_inventory_list(layout, scene, current_items)

        # Resumen de mínimos pendientes a la izquierda; Buscar y Herramientas a la derecha.
        layout.separator()
        footer = layout.row(align=True)
        missing = get_missing_requirements(scene)

        status = footer.row(align=True)
        if missing:
            short_names = [f"{item.name[:9]} ×{deficit}" for item, _current, deficit in missing[:2]]
            summary = "Faltan: " + ", ".join(short_names)
            if len(missing) > 2:
                summary += f" +{len(missing) - 2}"
            status.label(text=summary, icon="ERROR")
        else:
            status.label(text="Mínimos cubiertos", icon="CHECKMARK")

        status.operator_context = "INVOKE_DEFAULT"
        status.operator(
            "etk.open_missing_items_popup",
            text="",
            icon="INFO",
        )

        actions = footer.row(align=True)
        actions.alignment = "RIGHT"
        actions.operator_context = "INVOKE_DEFAULT"
        actions.operator(
            "etk.open_search_popup",
            text="Buscar",
            icon="VIEWZOOM",
        )
        actions.operator(
            "etk.open_tools_popup",
            text="",
            icon="TOOL_SETTINGS",
        )


# ============================================================================
# 12. REGISTRO Y DESREGISTRO
# ============================================================================


CLASSES = (
    ETK_PG_TexturePath,
    ETK_PG_InventoryItem,
    ETK_PG_ScenarioSettings,
    ETK_OT_add_inventory_item,
    ETK_OT_assign_inventory_files,
    ETK_OT_select_item_textures,
    ETK_OT_remove_item_texture,
    ETK_OT_open_item_details_popup,
    ETK_OT_import_terrain,
    ETK_OT_select_terrain_textures,
    ETK_OT_remove_terrain_texture,
    ETK_OT_open_terrain_details_popup,
    ETK_OT_place_inventory_item,
    ETK_OT_move_object_to_terrain_origin,
    ETK_OT_capture_center_shortcut,
    ETK_OT_remove_inventory_item,
    ETK_OT_open_missing_items_popup,
    ETK_OT_open_search_popup,
    ETK_OT_open_tools_popup,
    VIEW3D_PT_environment_toolkit,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)

    bpy.types.Scene.etk_items = CollectionProperty(type=ETK_PG_InventoryItem)
    bpy.types.Scene.etk_scenario_settings = CollectionProperty(type=ETK_PG_ScenarioSettings)
    bpy.types.Scene.etk_center_shortcut_key = StringProperty(
        name="Tecla del atajo", default="G",
    )
    bpy.types.Scene.etk_center_shortcut_ctrl = BoolProperty(
        name="Ctrl", default=True, update=on_center_shortcut_changed,
    )
    bpy.types.Scene.etk_center_shortcut_shift = BoolProperty(
        name="Shift", default=True, update=on_center_shortcut_changed,
    )
    bpy.types.Scene.etk_center_shortcut_alt = BoolProperty(
        name="Alt", default=False, update=on_center_shortcut_changed,
    )
    bpy.types.Scene.etk_scenario = EnumProperty(
        name="Escenario",
        description="Selecciona el tipo de entorno que estás creando",
        items=SCENARIO_ITEMS,
        default="NONE",
        update=on_scenario_changed,
    )
    bpy.types.Scene.etk_search = StringProperty(
        name="Buscar",
        description="Filtra los elementos del inventario por nombre o categoría",
        default="",
    )

    preview_collection()

    # Limpia referencias vacías antiguas, pero NO crea ningún Terrain.
    if bpy.context.scene is not None:
        cleanup_legacy_terrain_anchors(bpy.context.scene)

    # Carga el perfil y restaura el atajo, pero NO crea ningún Terrain.
    if bpy.context.scene is not None and bpy.context.scene.etk_scenario != "NONE":
        ensure_scenario_profile(bpy.context.scene, bpy.context.scene.etk_scenario)
        get_scenario_settings(bpy.context.scene, bpy.context.scene.etk_scenario, create=True)
        update_terrain_visibility(bpy.context.scene, bpy.context.scene.etk_scenario)
    register_center_shortcut(bpy.context.scene)

    if etk_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(etk_load_post)
    if etk_depsgraph_update_post not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(etk_depsgraph_update_post)


def unregister():
    global _PREVIEW_COLLECTION

    unregister_center_shortcut()
    if etk_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(etk_load_post)
    if etk_depsgraph_update_post in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(etk_depsgraph_update_post)

    if hasattr(bpy.types.Scene, "etk_center_shortcut_alt"):
        del bpy.types.Scene.etk_center_shortcut_alt
    if hasattr(bpy.types.Scene, "etk_center_shortcut_shift"):
        del bpy.types.Scene.etk_center_shortcut_shift
    if hasattr(bpy.types.Scene, "etk_center_shortcut_ctrl"):
        del bpy.types.Scene.etk_center_shortcut_ctrl
    if hasattr(bpy.types.Scene, "etk_center_shortcut_key"):
        del bpy.types.Scene.etk_center_shortcut_key
    if hasattr(bpy.types.Scene, "etk_scenario_settings"):
        del bpy.types.Scene.etk_scenario_settings

    if hasattr(bpy.types.Scene, "etk_search"):
        del bpy.types.Scene.etk_search
    if hasattr(bpy.types.Scene, "etk_scenario"):
        del bpy.types.Scene.etk_scenario
    if hasattr(bpy.types.Scene, "etk_items"):
        del bpy.types.Scene.etk_items

    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)

    if _PREVIEW_COLLECTION is not None:
        bpy.utils.previews.remove(_PREVIEW_COLLECTION)
        _PREVIEW_COLLECTION = None


if __name__ == "__main__":
    register()
