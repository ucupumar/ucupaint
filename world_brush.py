import bpy
from bpy.props import BoolProperty, FloatProperty
from bpy_extras import view3d_utils
from mathutils import Vector

MIN_PIXEL_SIZE = 1
MAX_PIXEL_SIZE = 5000

VIEW_CHECK_INTERVAL = 0.1

MOUSE_EVENT_TYPES = {
    'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'LEFTMOUSE', 'PEN', 'ERASER',
    'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM',
}

_runtime_state = {
    'running': False,
    'stop_requested': False,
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


def raycast_active_object(context, region, region_3d, region_coord):
    obj = context.active_object
    if obj is None or obj.type != 'MESH':
        return None

    ray_origin = view3d_utils.region_2d_to_origin_3d(region, region_3d, region_coord)
    ray_direction = view3d_utils.region_2d_to_vector_3d(region, region_3d, region_coord)

    world_to_local = obj.matrix_world.inverted()
    local_origin = world_to_local @ ray_origin
    local_direction = (world_to_local.to_3x3() @ ray_direction).normalized()

    depsgraph = context.evaluated_depsgraph_get()
    try:
        is_hit, hit_location, _hit_normal, _face_index = obj.ray_cast(local_origin, local_direction, depsgraph=depsgraph)
    except (RuntimeError, ValueError):
        return None

    if not is_hit:
        return None
    return obj.matrix_world @ hit_location


def world_diameter_to_pixels(region, region_3d, world_point, world_diameter):
    view_right = region_3d.view_rotation @ Vector((1.0, 0.0, 0.0))
    edge_point = world_point + view_right * (world_diameter / 2)

    center_2d = view3d_utils.location_3d_to_region_2d(region, region_3d, world_point)
    edge_2d = view3d_utils.location_3d_to_region_2d(region, region_3d, edge_point)
    if center_2d is None or edge_2d is None:
        return None
    return (edge_2d - center_2d).length * 2


class YWorldSpaceBrush(bpy.types.Operator):
    bl_idname = 'paint.y_world_space_brush'
    bl_label = 'World Space Brush'
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        if _runtime_state['running']:
            _runtime_state['stop_requested'] = True
            self.tag_redraw_all(context)
            return {'FINISHED'}

        _runtime_state['running'] = True
        _runtime_state['stop_requested'] = False

        self.last_mouse_x = event.mouse_x
        self.last_mouse_y = event.mouse_y
        self.last_set_pixel_diameter = None
        self.last_world_size = None
        self.last_view_matrix = None
        self.needs_init = True

        self.timer = context.window_manager.event_timer_add(VIEW_CHECK_INTERVAL, window=context.window)
        context.window_manager.modal_handler_add(self)

        self.update_brush(context, event.mouse_x, event.mouse_y)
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
            self.needs_init = True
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

        area, region, region_3d = find_view3d_under_mouse(context, mouse_x, mouse_y)
        if region is None or region_3d is None:
            return

        current_pixel_diameter = get_pixel_diameter(size_owner)

        if (not self.needs_init and self.last_set_pixel_diameter is not None
                and current_pixel_diameter != self.last_set_pixel_diameter
                and self.last_set_pixel_diameter > 0):
            ratio = current_pixel_diameter / self.last_set_pixel_diameter
            scene.yp_world_brush_size = scene.yp_world_brush_size * ratio
            self.last_set_pixel_diameter = current_pixel_diameter
            self.last_world_size = scene.yp_world_brush_size
            return

        if only_if_changed:
            view_matrix = region_3d.view_matrix.copy()
            view_unchanged = self.last_view_matrix is not None and view_matrix == self.last_view_matrix
            size_unchanged = self.last_world_size == scene.yp_world_brush_size
            if view_unchanged and size_unchanged:
                return

        region_coord = (mouse_x - region.x, mouse_y - region.y)
        hit_point = raycast_active_object(context, region, region_3d, region_coord)
        if hit_point is None:
            return

        self.last_view_matrix = region_3d.view_matrix.copy()

        if self.needs_init:
            pixels_per_unit = world_diameter_to_pixels(region, region_3d, hit_point, 1.0)
            if pixels_per_unit and pixels_per_unit > 0:
                scene.yp_world_brush_size = current_pixel_diameter / pixels_per_unit
            self.needs_init = False

        target_pixel_diameter = world_diameter_to_pixels(region, region_3d, hit_point, scene.yp_world_brush_size)
        if target_pixel_diameter is None:
            return

        set_pixel_diameter(size_owner, target_pixel_diameter)
        self.last_set_pixel_diameter = get_pixel_diameter(size_owner)
        self.last_world_size = scene.yp_world_brush_size


def draw_world_brush_ui(layout, context):
    is_running = is_world_brush_running()
    row = layout.row(align=True)
    row.operator(
        'paint.y_world_space_brush',
        text='World Space Brush',
        icon='WORLD',
        depress=is_running,
    )
    if is_running:
        row.prop(context.scene, 'yp_world_brush_size', text='')


def draw_tool_header(self, context):
    if context.mode != 'PAINT_TEXTURE':
        return
    self.layout.separator()
    draw_world_brush_ui(self.layout, context)


classes = (
    YWorldSpaceBrush,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.Scene.yp_world_brush_size = FloatProperty(
        name='World Brush Size',
        description='Brush diameter on the model surface, used when World Space Brush is enabled',
        default=0.1,
        min=0.00001,
        soft_max=10.0,
        precision=4,
        subtype='DISTANCE',
        unit='LENGTH',
    )

    bpy.types.VIEW3D_HT_tool_header.append(draw_tool_header)


def unregister():
    _runtime_state['stop_requested'] = True

    bpy.types.VIEW3D_HT_tool_header.remove(draw_tool_header)

    del bpy.types.Scene.yp_world_brush_size

    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
