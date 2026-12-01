import math
import bpy
import numpy
from bpy.props import EnumProperty, FloatProperty
from bpy.app.handlers import persistent
from bpy_extras import view3d_utils
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

MIN_PIXEL_SIZE = 1
MAX_PIXEL_SIZE = 5000

FALLBACK_IMAGE_RESOLUTION = 1024

VIEW_CHECK_INTERVAL = 0.1

DERIVATIVE_STEP = 0.001

MOUSE_EVENT_TYPES = {
    'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'LEFTMOUSE', 'PEN', 'ERASER',
    'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM',
}

_runtime_state = {
    'running': False,
    'stop_requested': False,
}

_mesh_cache = {
    'key': None,
    'dirty': True,
    'bvh': None,
    'positions': None,
    'tri_vertices': None,
    'tri_uvs': None,
}


def is_world_brush_running():
    return _runtime_state['running']


def brush_size_is_diameter():
    return bpy.app.version >= (5, 0, 0)


def get_unified_paint_settings(context):
    tool_settings = context.tool_settings
    image_paint = tool_settings.image_paint
    unified_settings = getattr(image_paint, 'unified_paint_settings', None)
    if unified_settings is None:
        unified_settings = getattr(tool_settings, 'unified_paint_settings', None)
    return unified_settings


def get_size_owner(context):
    brush = context.tool_settings.image_paint.brush
    if brush is None:
        return None
    unified_settings = get_unified_paint_settings(context)

    use_unified_size = getattr(brush, 'use_unified_size', None)
    if use_unified_size is None and unified_settings is not None:
        use_unified_size = getattr(unified_settings, 'use_unified_size', False)

    if use_unified_size and unified_settings is not None:
        return unified_settings
    return brush


def get_pixel_diameter(size_owner):
    size_value = size_owner.size
    return size_value if brush_size_is_diameter() else size_value * 2


def set_pixel_diameter(size_owner, pixel_diameter):
    size_value = pixel_diameter if brush_size_is_diameter() else pixel_diameter / 2
    size_value = int(round(max(MIN_PIXEL_SIZE, min(MAX_PIXEL_SIZE, size_value))))
    if size_owner.size != size_value:
        size_owner.size = size_value
    return size_owner.size


def get_paint_image(context):
    image_paint = context.tool_settings.image_paint
    if image_paint.mode == 'IMAGE':
        return image_paint.canvas
    obj = context.active_object
    material = obj.active_material if obj else None
    if material and len(material.texture_paint_images):
        try:
            return material.texture_paint_images[material.paint_active_slot]
        except IndexError:
            return None
    return None


def get_image_resolution(context):
    image = get_paint_image(context)
    if image is not None:
        width, height = image.size[0], image.size[1]
        if width > 0 and height > 0:
            return width, height, image
    return FALLBACK_IMAGE_RESOLUTION, FALLBACK_IMAGE_RESOLUTION, None


@persistent
def mark_mesh_cache_dirty(scene, depsgraph):
    cached_key = _mesh_cache['key']
    if cached_key is None:
        return
    for update in depsgraph.updates:
        updated_id = update.id
        if isinstance(updated_id, bpy.types.Object) and updated_id.name == cached_key[0] and update.is_updated_geometry:
            _mesh_cache['dirty'] = True
            return
        if isinstance(updated_id, bpy.types.Mesh) and update.is_updated_geometry:
            _mesh_cache['dirty'] = True
            return


def get_mesh_cache(context, obj):
    uv_layer = obj.data.uv_layers.active
    uv_name = uv_layer.name if uv_layer else ''
    cache_key = (obj.name, uv_name)

    if _mesh_cache['key'] == cache_key and not _mesh_cache['dirty'] and _mesh_cache['bvh'] is not None:
        return _mesh_cache

    depsgraph = context.evaluated_depsgraph_get()
    evaluated_object = obj.evaluated_get(depsgraph)
    evaluated_mesh = evaluated_object.to_mesh()
    try:
        if hasattr(evaluated_mesh, 'calc_loop_triangles'):
            evaluated_mesh.calc_loop_triangles()

        vertex_count = len(evaluated_mesh.vertices)
        triangle_count = len(evaluated_mesh.loop_triangles)
        loop_count = len(evaluated_mesh.loops)

        positions = numpy.empty(vertex_count * 3, dtype=numpy.float32)
        evaluated_mesh.vertices.foreach_get('co', positions)
        positions.shape = (vertex_count, 3)

        tri_vertices = numpy.empty(triangle_count * 3, dtype=numpy.int32)
        evaluated_mesh.loop_triangles.foreach_get('vertices', tri_vertices)
        tri_vertices.shape = (triangle_count, 3)

        tri_uvs = None
        evaluated_uv_layer = evaluated_mesh.uv_layers.get(uv_name) if uv_name else None
        if evaluated_uv_layer is not None:
            tri_loops = numpy.empty(triangle_count * 3, dtype=numpy.int32)
            evaluated_mesh.loop_triangles.foreach_get('loops', tri_loops)
            loop_uvs = numpy.empty(loop_count * 2, dtype=numpy.float32)
            evaluated_uv_layer.data.foreach_get('uv', loop_uvs)
            loop_uvs.shape = (loop_count, 2)
            tri_uvs = loop_uvs[tri_loops].reshape(triangle_count, 3, 2)

        bvh = BVHTree.FromPolygons(positions.tolist(), tri_vertices.tolist(), all_triangles=True)
    finally:
        evaluated_object.to_mesh_clear()

    _mesh_cache.update({
        'key': cache_key,
        'dirty': False,
        'bvh': bvh,
        'positions': positions,
        'tri_vertices': tri_vertices,
        'tri_uvs': tri_uvs,
    })
    return _mesh_cache


def raycast_surface(context, region, region_3d, region_coord):
    obj = context.active_object
    if obj is None or obj.type != 'MESH':
        return None

    mesh_cache = get_mesh_cache(context, obj)

    ray_origin = view3d_utils.region_2d_to_origin_3d(region, region_3d, region_coord)
    ray_direction = view3d_utils.region_2d_to_vector_3d(region, region_3d, region_coord)

    world_to_local = obj.matrix_world.inverted()
    local_origin = world_to_local @ ray_origin
    local_direction = (world_to_local.to_3x3() @ ray_direction).normalized()

    hit_location, _hit_normal, triangle_index, _distance = mesh_cache['bvh'].ray_cast(local_origin, local_direction)
    if hit_location is None or triangle_index is None:
        return None
    return obj.matrix_world @ hit_location, triangle_index


def get_triangle_surface_data(context, triangle_index, size_space):
    obj = context.active_object
    mesh_cache = _mesh_cache
    vertex_indices = mesh_cache['tri_vertices'][triangle_index]
    matrix_world = obj.matrix_world
    corners_world = [matrix_world @ Vector(mesh_cache['positions'][vertex_index]) for vertex_index in vertex_indices]

    if size_space == 'UV':
        if mesh_cache['tri_uvs'] is None:
            return None
        width, height, _image = get_image_resolution(context)
        corner_uvs = mesh_cache['tri_uvs'][triangle_index]
        surface_coords = [Vector((float(uv[0]) * width, float(uv[1]) * height)) for uv in corner_uvs]
    else:
        edge_first = corners_world[1] - corners_world[0]
        edge_second = corners_world[2] - corners_world[0]
        face_normal = edge_first.cross(edge_second)
        if edge_first.length == 0 or face_normal.length == 0:
            return None
        axis_u = edge_first.normalized()
        axis_v = face_normal.normalized().cross(axis_u)
        surface_coords = [Vector((0.0, 0.0)),
                          Vector((edge_first.dot(axis_u), edge_first.dot(axis_v))),
                          Vector((edge_second.dot(axis_u), edge_second.dot(axis_v)))]

    return corners_world, surface_coords


def get_surface_units_per_pixel(context, region, region_3d, hit_point, triangle_index, size_space, fit_mode):
    triangle_data = get_triangle_surface_data(context, triangle_index, size_space)
    if triangle_data is None:
        return None
    corners_world, surface_coords = triangle_data

    edge_first_world = corners_world[1] - corners_world[0]
    edge_second_world = corners_world[2] - corners_world[0]

    hit_screen = view3d_utils.location_3d_to_region_2d(region, region_3d, hit_point)
    step_first_screen = view3d_utils.location_3d_to_region_2d(region, region_3d, hit_point + edge_first_world * DERIVATIVE_STEP)
    step_second_screen = view3d_utils.location_3d_to_region_2d(region, region_3d, hit_point + edge_second_world * DERIVATIVE_STEP)
    if hit_screen is None or step_first_screen is None or step_second_screen is None:
        return None

    screen_derivative_first = (step_first_screen - hit_screen) / DERIVATIVE_STEP
    screen_derivative_second = (step_second_screen - hit_screen) / DERIVATIVE_STEP
    screen_from_parameter = Matrix((
        (screen_derivative_first.x, screen_derivative_second.x),
        (screen_derivative_first.y, screen_derivative_second.y),
    ))

    surface_edge_first = surface_coords[1] - surface_coords[0]
    surface_edge_second = surface_coords[2] - surface_coords[0]
    surface_from_parameter = Matrix((
        (surface_edge_first.x, surface_edge_second.x),
        (surface_edge_first.y, surface_edge_second.y),
    ))

    if abs(screen_from_parameter.determinant()) < 1e-9:
        return None
    surface_from_screen = surface_from_parameter @ screen_from_parameter.inverted()

    area_scale = abs(surface_from_screen.determinant())
    if area_scale <= 0:
        return None

    if fit_mode == 'MAX':
        squared_sum = sum(surface_from_screen[row][column] ** 2 for row in range(2) for column in range(2))
        discriminant = max(0.0, squared_sum * squared_sum - 4 * area_scale * area_scale)
        return math.sqrt((squared_sum + math.sqrt(discriminant)) / 2)

    return math.sqrt(area_scale)


def find_view3d_under_mouse(context, mouse_x, mouse_y):
    screen = context.window.screen if context.window else None
    if screen is None:
        return None, None, None
    for area in screen.areas:
        if area.type != 'VIEW_3D':
            continue
        if not (area.x <= mouse_x < area.x + area.width and area.y <= mouse_y < area.y + area.height):
            continue
        for region in area.regions:
            if region.type != 'WINDOW':
                continue
            if region.x <= mouse_x < region.x + region.width and region.y <= mouse_y < region.y + region.height:
                region_3d = region.data
                if region_3d is None:
                    region_3d = area.spaces.active.region_3d
                return area, region, region_3d
    return None, None, None


def get_target_size(scene):
    if scene.yp_brush_size_space == 'UV':
        return scene.yp_brush_uv_size
    return scene.yp_world_brush_size


def set_target_size(scene, value):
    if scene.yp_brush_size_space == 'UV':
        scene.yp_brush_uv_size = value
    else:
        scene.yp_world_brush_size = value


class YWorldSpaceBrush(bpy.types.Operator):
    bl_idname = 'paint.y_world_space_brush'
    bl_description = 'Keep the texture paint brush at a constant size on the model (in UV texels or world units), no matter how close, far or tilted the surface is'
    bl_label = 'Fixed Brush Size'
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        if _runtime_state['running']:
            _runtime_state['stop_requested'] = True
            self.tag_redraw_all(context)
            return {'FINISHED'}

        _runtime_state['running'] = True
        _runtime_state['stop_requested'] = False
        _mesh_cache['dirty'] = True

        self.last_mouse_x = event.mouse_x
        self.last_mouse_y = event.mouse_y
        self.last_set_pixel_diameter = None
        self.last_state_signature = None

        self.timer = context.window_manager.event_timer_add(VIEW_CHECK_INTERVAL, window=context.window)
        context.window_manager.modal_handler_add(self)

        self.tag_redraw_all(context)
        return {'RUNNING_MODAL'}

    def tag_redraw_all(self, context):
        screen = context.window.screen if context.window else None
        if screen is None:
            return
        for area in screen.areas:
            area.tag_redraw()

    def finish(self, context):
        if getattr(self, 'timer', None) is not None:
            context.window_manager.event_timer_remove(self.timer)
            self.timer = None
        _runtime_state['running'] = False
        _runtime_state['stop_requested'] = False
        self.tag_redraw_all(context)

    def modal(self, context, event):
        if _runtime_state['stop_requested']:
            self.finish(context)
            return {'CANCELLED'}

        if context.mode != 'PAINT_TEXTURE':
            return {'PASS_THROUGH'}

        if event.type in MOUSE_EVENT_TYPES:
            self.last_mouse_x = event.mouse_x
            self.last_mouse_y = event.mouse_y
            self.update_brush(context, event.mouse_x, event.mouse_y)

        elif event.type == 'TIMER':
            self.update_brush(context, self.last_mouse_x, self.last_mouse_y, only_if_changed=True)

        return {'PASS_THROUGH'}

    def update_brush(self, context, mouse_x, mouse_y, only_if_changed=False):
        scene = context.scene
        size_owner = get_size_owner(context)
        if size_owner is None:
            return

        current_pixel_diameter = get_pixel_diameter(size_owner)

        if (self.last_set_pixel_diameter is not None
                and current_pixel_diameter != self.last_set_pixel_diameter
                and self.last_set_pixel_diameter > 0):
            ratio = current_pixel_diameter / self.last_set_pixel_diameter
            set_target_size(scene, get_target_size(scene) * ratio)
            self.last_set_pixel_diameter = current_pixel_diameter
            return

        area, region, region_3d = find_view3d_under_mouse(context, mouse_x, mouse_y)
        if region is None or region_3d is None:
            return

        state_signature = (
            tuple(tuple(row) for row in region_3d.perspective_matrix),
            get_target_size(scene), scene.yp_brush_size_space, scene.yp_brush_size_fit,
            get_image_resolution(context)[:2], mouse_x, mouse_y,
        )
        if only_if_changed and state_signature == self.last_state_signature:
            return

        region_coord = (mouse_x - region.x, mouse_y - region.y)
        hit_result = raycast_surface(context, region, region_3d, region_coord)
        if hit_result is None:
            return
        hit_point, triangle_index = hit_result

        units_per_pixel = get_surface_units_per_pixel(
            context, region, region_3d, hit_point, triangle_index,
            scene.yp_brush_size_space, scene.yp_brush_size_fit)
        if not units_per_pixel or units_per_pixel <= 0:
            return

        self.last_state_signature = state_signature

        set_pixel_diameter(size_owner, get_target_size(scene) / units_per_pixel)
        self.last_set_pixel_diameter = get_pixel_diameter(size_owner)


def draw_world_brush_ui(layout, context):
    scene = context.scene
    is_running = is_world_brush_running()

    column = layout.column(align=True)
    row = column.row(align=True)
    row.operator('paint.y_world_space_brush', text='Fixed Brush Size', icon='UV' if scene.yp_brush_size_space == 'UV' else 'WORLD', depress=is_running)
    if not is_running:
        return

    row = column.row(align=True)
    row.prop(scene, 'yp_brush_size_space', expand=True)
    row = column.row(align=True)
    if scene.yp_brush_size_space == 'UV':
        row.prop(scene, 'yp_brush_uv_size', text='Size')
    else:
        row.prop(scene, 'yp_world_brush_size', text='Size')
    row.prop(scene, 'yp_brush_size_fit', text='')

    if scene.yp_brush_size_space == 'UV':
        obj = context.active_object
        if obj and obj.type == 'MESH' and not obj.data.uv_layers.active:
            column.label(text='No active UV map', icon='ERROR')
        else:
            width, height, image = get_image_resolution(context)
            if image is None:
                column.label(text='No paint image, assuming ' + str(width) + ' px', icon='INFO')


def draw_tool_header(self, context):
    if context.mode != 'PAINT_TEXTURE':
        return
    scene = context.scene
    layout = self.layout
    layout.separator()
    row = layout.row(align=True)
    row.operator('paint.y_world_space_brush', text='', icon='UV' if scene.yp_brush_size_space == 'UV' else 'WORLD', depress=is_world_brush_running())
    if is_world_brush_running():
        sub_row = row.row(align=True)
        sub_row.ui_units_x = 5
        if scene.yp_brush_size_space == 'UV':
            sub_row.prop(scene, 'yp_brush_uv_size', text='')
        else:
            sub_row.prop(scene, 'yp_world_brush_size', text='')


def mark_cache_dirty_update(self, context):
    _mesh_cache['dirty'] = True


classes = (
    YWorldSpaceBrush,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.Scene.yp_brush_size_space = EnumProperty(
        name='Brush Size Space',
        description='What the fixed brush size is measured in',
        items=(
            ('UV', 'UV', 'Size in texels of the painted image, the brush always covers the same amount of texture'),
            ('WORLD', 'World', 'Size in scene units, the brush always covers the same area of the model'),
        ),
        default='UV',
        update=mark_cache_dirty_update,
    )

    bpy.types.Scene.yp_brush_size_fit = EnumProperty(
        name='Tilt Compensation',
        description='How the screen circle is matched to the size on surfaces tilted away from the view',
        items=(
            ('AVERAGE', 'Average', 'The brush covers the same surface area as a circle of the set size'),
            ('MAX', 'Max', 'The brush never reaches further than the set size, on tilted faces it gets narrower'),
        ),
        default='AVERAGE',
    )

    bpy.types.Scene.yp_brush_uv_size = FloatProperty(
        name='Brush Size (Texels)',
        description='Brush diameter in texels of the painted image',
        default=32.0,
        min=0.1,
        soft_max=2048.0,
        precision=1,
    )

    bpy.types.Scene.yp_world_brush_size = FloatProperty(
        name='Brush Size (World)',
        description='Brush diameter on the model surface in scene units',
        default=0.1,
        min=0.00001,
        soft_max=10.0,
        precision=4,
        subtype='DISTANCE',
        unit='LENGTH',
    )

    bpy.types.VIEW3D_HT_tool_header.append(draw_tool_header)
    bpy.app.handlers.depsgraph_update_post.append(mark_mesh_cache_dirty)


def unregister():
    _runtime_state['stop_requested'] = True

    if mark_mesh_cache_dirty in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(mark_mesh_cache_dirty)
    bpy.types.VIEW3D_HT_tool_header.remove(draw_tool_header)

    del bpy.types.Scene.yp_world_brush_size
    del bpy.types.Scene.yp_brush_uv_size
    del bpy.types.Scene.yp_brush_size_fit
    del bpy.types.Scene.yp_brush_size_space

    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

    _mesh_cache.update({'key': None, 'dirty': True, 'bvh': None, 'positions': None, 'tri_vertices': None, 'tri_uvs': None})
