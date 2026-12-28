"""Bake the posed character and use the real SCS exporter (no placeholder models)."""
from __future__ import annotations

import math
from pathlib import Path

import bpy
from mathutils import Matrix


def normalize_vertex_colors(mesh):
    from mathutils import Color
    # glTF vertex colours use 0..1; SCS uses 0..0.5 for the same intensity.
    source = mesh.color_attributes.active_color
    values = [tuple(item.color) for item in source.data] if source else None
    domain = source.domain if source else "CORNER"
    for name in ("Col", "Col_alpha"):
        old = mesh.color_attributes.get(name)
        if old:
            mesh.color_attributes.remove(old)
    rgb = mesh.color_attributes.new(name="Col", type="FLOAT_COLOR", domain=domain)
    alpha = mesh.color_attributes.new(name="Col_alpha", type="FLOAT_COLOR", domain=domain)
    # Adding another attribute may reallocate existing RNA layer handles.
    rgb = mesh.color_attributes["Col"]
    alpha = mesh.color_attributes["Col_alpha"]
    for index, item in enumerate(rgb.data):
        original = values[index] if values else (1, 1, 1, 1)
        color = Color(original[:3]).from_scene_linear_to_srgb()
        color = Color(tuple(max(0, min(1, v)) * 0.5 for v in color)).from_srgb_to_scene_linear()
        item.color = (*color, 1)
        a = max(0, min(1, original[3])) * 0.5
        converted = Color((a, a, a)).from_srgb_to_scene_linear()
        alpha.data[index].color = (*converted, 1)


def source_material(material):
    image, color = None, list(material.diffuse_color)
    extension = getattr(material, "vrm_addon_extension", None)
    if extension and extension.mtoon1.enabled:
        pbr = extension.mtoon1.pbr_metallic_roughness
        color = list(pbr.base_color_factor)
        image = pbr.base_color_texture.index.source
    elif getattr(material, "mmd_material", None):
        color = [*material.mmd_material.diffuse_color, material.mmd_material.alpha]
    if material.use_nodes:
        nodes = list(material.node_tree.nodes)
        if image is None:
            image_nodes = [n for n in nodes if n.type == "TEX_IMAGE" and n.image]
            ranked = sorted(image_nodes, key=lambda n: 0 if any(t in (n.name + n.label).lower()
                            for t in ("base", "main", "diffuse")) else 1)
            image = ranked[0].image if ranked else None
        for node in nodes:
            if node.type == "BSDF_PRINCIPLED" and not (extension and extension.mtoon1.enabled):
                if not getattr(material, "mmd_material", None):
                    color = list(node.inputs["Base Color"].default_value)
    return image, color


def material_for(source, base, asset, index, uv_name, appearance):
    from io_scs_tools.internals.structure import SectionData
    from io_scs_tools.utils.material import set_shader_data_to_material
    image, color = source_material(source)
    relative = f"vehicle/truck/upgrade/interior_decors/toyseat/{asset}/textures/t{index:03d}"
    target = base / (relative + ".tga")
    target.parent.mkdir(parents=True, exist_ok=True)
    if image:
        from array import array
        # Image.copy() does not reliably copy the pixel buffer of packed images.
        width, height = image.size
        if not width or not height:
            raise RuntimeError("テクスチャの画素を読み込めません: " + image.name)
        buffer = array("f", [0.0]) * (width * height * 4)
        image.pixels.foreach_get(buffer)
        if float(color[3]) < 0.999:
            for index_a in range(3, len(buffer), 4):
                buffer[index_a] *= max(0.0, float(color[3]))
        copied = bpy.data.images.new(f"export_texture_{index}", width=width, height=height, alpha=True)
        copied.colorspace_settings.name = image.colorspace_settings.name
        copied.pixels.foreach_set(buffer)
        copied.filepath_raw = str(target)
        copied.file_format = "TARGA"
        copied.save()
        bpy.data.images.remove(copied)
    else:
        copied = bpy.data.images.new(f"solid_{index}", width=4, height=4, alpha=True)
        copied.generated_color = (1, 1, 1, float(color[3]))
        copied.filepath_raw = str(target)
        copied.file_format = "TARGA"
        copied.save()
        bpy.data.images.remove(copied)
    (base / (relative + ".tobj")).write_text(f'map 2d /{relative}.tga\naddr repeat repeat\n', encoding="ascii")
    transparent = source.blend_method != "OPAQUE" or float(color[3]) < 0.999
    effect = "eut2.dif.a" if transparent else "eut2.dif"
    if source.blend_method == "BLEND":
        effect += ".over"
    material = bpy.data.materials.new(f"{asset}_m{index:03d}")
    material.use_nodes = True
    material.scs_props.active_shader_preset_name = "<imported>"
    material.scs_props.mat_effect_name = effect
    material["scs_tex_aliases"] = {"0": uv_name}
    section = SectionData("Material")
    section.props = [("Alias", material.name), ("Effect", effect), ("Flags", 0)]
    ambient = max(0.0, min(1.0, float(appearance.get("ambient", 0.0))))
    brightness = max(0.5, min(1.5, float(appearance.get("brightness", 100.0)) / 100.0))
    diffuse = tuple(max(0.0, float(channel) * brightness) for channel in color[:3])
    for name, kind, value in (("diffuse", "FLOAT3", diffuse), ("specular", "FLOAT3", (0.0, 0.0, 0.0)),
                               ("shininess", "FLOAT", (50.0,)), ("add_ambient", "FLOAT", (ambient,)),
                               ("reflection", "FLOAT", (0.0,))):
        attribute = SectionData("Attribute")
        attribute.props = [("Format", kind), ("Tag", name), ("Value", value)]
        section.sections.append(attribute)
    texture = SectionData("Texture")
    texture.props = [("Tag", "texture[0]:texture_base"), ("Value", "/" + relative)]
    section.sections.append(texture)
    set_shader_data_to_material(material, section, is_import=True)
    for item in material.scs_props.shader_texture_base_uv:
        item.value = uv_name
    for item in material.scs_props.custom_tex_coord_maps:
        item.value = uv_name
    return material


def export_character(config, character, anchors):
    from io_scs_tools.utils import get_scs_globals
    from io_scs_tools.internals import looks
    base = Path(config["base"])
    base.mkdir(parents=True, exist_ok=True)
    asset = config["project"]["asset_id"]
    appearance = config["project"].get("appearance", {})
    create_icons(base, asset)
    key = config["vehicle"]["record"]["key"]
    globals_ = get_scs_globals()
    globals_.scs_project_path = str(base)
    globals_.export_scope = "selection"
    globals_.export_pim_file = True
    globals_.export_pit_file = True
    globals_.export_pic_file = False
    globals_.export_scale = 1.0
    depsgraph = bpy.context.evaluated_depsgraph_get()
    baked = []
    materials = {}
    for source in sorted(character, key=lambda o: o.name):
        if source.type != "MESH" or source.hide_render:
            continue
        if getattr(source, "mmd_type", "NONE") in {"RIGID_BODY", "JOINT"}:
            continue
        evaluated = source.evaluated_get(depsgraph)
        mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=depsgraph)
        if not mesh.polygons:
            bpy.data.meshes.remove(mesh)
            continue
        # Mesh transforms are baked, not placed on the SCS Root (the exporter removes Root transforms).
        mesh.transform(source.matrix_world)
        mesh.update()
        normalize_vertex_colors(mesh)
        if not mesh.uv_layers:
            mesh.uv_layers.new(name="UVMap")
        uv_name = mesh.uv_layers.active.name
        source_mats = list(mesh.materials)
        material_indices = [polygon.material_index for polygon in mesh.polygons]
        mesh.materials.clear()
        if not source_mats:
            source_mats = [bpy.data.materials.new("Untextured")]
        for original in source_mats:
            if original is None:
                original = bpy.data.materials.new("Untextured")
            identity = (original.name, uv_name)
            if identity not in materials:
                materials[identity] = material_for(original, base, asset, len(materials), uv_name, appearance)
            mesh.materials.append(materials[identity])
        # Clearing Blender material slots resets polygon indices to zero.
        for polygon, index in zip(mesh.polygons, material_indices):
            polygon.material_index = index
        mesh.update()
        baked.append(mesh)
    if not baked:
        raise RuntimeError("書き出せる人物メッシュがありません。")
    paths = {}
    for view in ("interior", "exterior"):
        name = key + ("_i" if view == "interior" else "_e")
        bpy.ops.object.select_all(action="DESELECT")
        root = bpy.data.objects.new(name, None)
        bpy.context.scene.collection.objects.link(root)
        bpy.context.view_layer.objects.active = root
        root.select_set(True)
        root.scs_props.empty_object_type = "SCS_Root"
        root.matrix_world = Matrix.Identity(4)
        export_objects = []
        for index, mesh in enumerate(baked):
            copy = mesh.copy()
            # Character positions are relative to the selected view's own attachment point.
            origin_change = Matrix.Translation(anchors[view].translation - anchors["interior"].translation)
            copy.transform(anchors[view].inverted() @ origin_change)
            obj = bpy.data.objects.new(f"body_{index}", copy)
            bpy.context.scene.collection.objects.link(obj)
            obj.parent = root
            obj.scs_props.scs_part = "defaultpart"
            obj.select_set(True)
            export_objects.append(obj)
        if not root.scs_object_part_inventory:
            part = root.scs_object_part_inventory.add()
            part.name = "defaultpart"
        if not root.scs_object_look_inventory:
            look = root.scs_object_look_inventory.add()
            look.name = "default"
            look.id = 0
        looks.add_look(root, root.scs_object_look_inventory[0].id)
        directory = base / f"vehicle/truck/upgrade/interior_decors/toyseat/{asset}"
        directory.mkdir(parents=True, exist_ok=True)
        root.select_set(True)
        bpy.context.view_layer.objects.active = root
        from io_scs_tools.exp import pix
        bpy.context.view_layer.update()
        result = pix.export(str(directory), "", root, export_objects)
        if not result or not (directory / (name + ".pim")).is_file() or not (directory / (name + ".pit")).is_file():
            raise RuntimeError("SCSモデル書き出しに失敗しました: " + name)
        paths[view] = "/" + (directory / (name + ".pmd")).relative_to(base).as_posix()
        for obj in export_objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.objects.remove(root, do_unlink=True)
    return paths


def save_passenger_icon(path, size, file_format, alpha=False):
    """元の助手席シルエットを縦横比を保ったまま画像の中央に描く。"""
    width, height = size
    image = bpy.data.images.new("Passenger icon", width=width, height=height, alpha=alpha)
    left, bottom = (width - 128) // 2, (height - 128) // 2
    pixels = []
    for row in range(height):
        y = row - bottom
        for column in range(width):
            x = column - left
            head = (x - 64) ** 2 + (y - 90) ** 2 < 16 ** 2
            body = 46 < x < 82 and 35 < y < 74
            seat = (30 < x < 39 and 24 < y < 86) or (30 < x < 94 and 24 < y < 32)
            pixels.extend((0.92, 0.97, 1.0, 1.0) if head or body else
                          (0.18, 0.75, 0.65, 1.0) if seat else (0.025, 0.075, 0.12, 1.0))
    try:
        image.pixels[:] = pixels
        image.filepath_raw = str(path)
        image.file_format = file_format
        image.save()
    finally:
        bpy.data.images.remove(image)


def create_icons(base, asset):
    # 車内のアクセサリ選択用は128角。MODマネージャー用はSCS指定の276×162 JPEG。
    ui = base / "material/ui/accessory"
    ui.mkdir(parents=True, exist_ok=True)
    save_passenger_icon(ui / (asset + ".tga"), (128, 128), "TARGA", alpha=True)
    (ui / (asset + ".tobj")).write_text(
        f"map 2d /material/ui/accessory/{asset}.tga\naddr clamp_to_edge clamp_to_edge\n", encoding="ascii")
    (ui / (asset + ".mat")).write_text(
        f'material : "ui" {{\n texture : "{asset}.tobj"\n texture_name : "texture"\n}}\n', encoding="ascii")
    save_passenger_icon(base / "mod_icon.jpg", (276, 162), "JPEG")
