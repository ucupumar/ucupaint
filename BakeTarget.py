import bpy, time
from .common import *
from bpy.props import *
from .bake_common import *
from . import BakeInfo, BaseOperator, UDIM

rgbw_items = (
    ('0', 'R', ''),
    ('1', 'G', ''),
    ('2', 'B', ''),
    ('3', 'RGB to BW', ''),
)

normal_type_items = (
    ('COMBINED', 'Combined Normal', ''),
    ('DISPLACEMENT', 'Displacement', ''),
    ('OVERLAY_ONLY', 'Normal Without Bump', ''),
    ('VECTOR_DISPLACEMENT', 'Vector Displacement', ''),
)

def update_active_bake_target_index(self, context):
    yp = self
    tree = self.id_data
    try: bt = yp.bake_targets[yp.active_bake_target_index]
    except: return

    bt_node = tree.nodes.get(bt.baked_node)

    if bt.data_type == 'IMAGE':
        if bt_node and bt_node.image:
            update_image_editor_image(context, bt_node.image)
        else:
            update_image_editor_image(context, None)
    elif bt.data_type == 'VCOL':
        obj = context.object
        if obj and obj.type == 'MESH' and bt_node:
            vcols = get_vertex_colors(obj)
            vcol = vcols.get(bt_node.attribute_name)
            if vcol: set_active_vertex_color(obj, vcol)

def update_bake_target_height_normalize(self, context):
    if not self.height_normalize:
        self.hdr = True

class YBakeTargetChannel(bpy.types.PropertyGroup):

    channel_name : StringProperty(
        name = 'Channel Source Name',
        description = 'Channel source name for bake target',
        default = ''
    )

    # TODO: Option to use entire luminosity value rather than using only one subchannel
    subchannel_index : EnumProperty(
        name = 'Subchannel',
        description = 'Channel source RGBA index',
        items = rgbw_items,
        default = '0'
    )

    default_value : FloatProperty(
        name = 'Default Value',
        description = 'Channel default value',
        subtype = 'FACTOR',
        default = 0.0, min=0.0, max=1.0
    )

    normal_type : EnumProperty(
        name = 'Normal Channel Type',
        description = 'Normal channel source type',
        items = normal_type_items,
        default = 'COMBINED'
    )

    invert_value : BoolProperty(
        name = 'Invert Value',
        description = 'Invert value',
        default = False
    )

def update_bake_target_name(self, context):
    yp = self.id_data.yp

    # Check for channel that uses the bake target
    for ch in yp.channels:
        if ch.bake_target_name == self.original_name:
            ch.bake_target_name = self.name

    self.original_name = self.name

def update_bake_target_bake_settings(self, context):
    ypui = bpy.context.window_manager.ypui
    # Expand the settings if custom setting is selected
    if self.bake_settings != 'GLOBAL':
        ypui.bake_target_ui.expand_bake_settings = True
        #self.expand_bake_settings = True
        #ypui.need_update = True

bake_settings_items = (
    ('GLOBAL', 'Use Node Settings', 'Use settings that appear when doing \'Bake '+get_addon_title()+' Node\''),
    ('CUSTOM', 'Custom', 'Use custom bake settings')
)

class YBakeTarget(bpy.types.PropertyGroup, BaseBakeProps, BakeInfo.BaseBakeInfoProps):
    name : StringProperty(
        name = 'Bake Target Name',
        description = 'Name of bake target name',
        default = '',
        update = update_bake_target_name
    )

    original_name : StringProperty(
        name = 'Original Bake Target Name',
        description = 'Original bake target name for updating',
        default = ''
    )

    data_type : EnumProperty(
        name = 'Bake Target Data Type',
        description = 'Bake target data type',
        items = (
            ('IMAGE', 'Image', '', 'IMAGE_DATA', 0),
            ('VCOL', get_vertex_color_label(), '', 'GROUP_VCOL', 1),
        ),
        default = 'IMAGE'
    )

    # Channel specific settings
    height_normalize : BoolProperty(
        name = 'Normalize Height',
        description = 'Normalize height channel output',
        default = True,
        update = update_bake_target_height_normalize
    )

    normal_includes_height : BoolProperty(
        name = 'Normal includes Height',
        description = 'Baked normal will includes normal from height',
        default = True
    )

    # Bake settings
    bake_settings : EnumProperty(
        name = 'Bake Settings',
        description = 'Bake settings for this bake target',
        items = bake_settings_items,
        default = 'GLOBAL',
        update = update_bake_target_bake_settings
    )

    # Deprecated
    use_float : BoolProperty(default=False)

    uv_map : StringProperty(default='', update=BaseOperator.update_uv_map_name)
    uv_map_coll : CollectionProperty(type=BaseOperator.YPropertyGroup)

    r : PointerProperty(type=YBakeTargetChannel)
    g : PointerProperty(type=YBakeTargetChannel)
    b : PointerProperty(type=YBakeTargetChannel)
    a : PointerProperty(type=YBakeTargetChannel)

    # Nodes
    image_node : StringProperty(default='') # Deprecated
    image_node_outside : StringProperty(default='')# Deprecated

    baked_node : StringProperty(default='')
    max_value_node : StringProperty(default='')

    separate_xyz : StringProperty(default='')
    invert_r : StringProperty(default='')
    invert_g : StringProperty(default='')
    invert_b : StringProperty(default='')
    invert_a : StringProperty(default='')

    baked_node_outside : StringProperty(default='')
    separate_xyz_outside : StringProperty(default='')
    invert_r_outside : StringProperty(default='')
    invert_g_outside : StringProperty(default='')
    invert_b_outside : StringProperty(default='')
    invert_a_outside : StringProperty(default='')

    # UI
    expand_content : BoolProperty(default=False)
    expand_bake_settings : BoolProperty(default=False)
    expand_r : BoolProperty(default=False)
    expand_g : BoolProperty(default=False)
    expand_b : BoolProperty(default=False)
    expand_a : BoolProperty(default=False)

class BaseBakeTargetGlobalSettings(BaseBakeProps, BakeInfo.BaseBakeInfoProps):
    bake_device : EnumProperty(
        name = 'Bake Device',
        description = 'Device to use for baking',
        items = bake_device_items,
        default = 'CPU'
    )

    necessary_only : BoolProperty(
        name = 'Only Bake Necessary Channels',  
        description = 'Enabling this will only bake the channels that at least has one layer (unconnected base layer is not counted)',
        default = True
    )

    use_float_for_normal : BoolProperty(
        name = 'Use Float for Normal',
        description = 'Use float image for baked normal',
        default = False
    )

    use_float_for_displacement : BoolProperty(
        name = 'Use Float for Height',
        description = 'Use float image for baked height',
        default = False
    )

    use_float_for_vector_displacement : BoolProperty(
        name = 'Use Float for Vector Displacement',
        description = 'Use float image for baked vector displacement',
        default = True
    )

    uv_map : StringProperty(default='', update=BaseOperator.update_uv_map_name)

    # Baked counters to make use bake target popover switch after baking
    baked_counters : IntProperty(default=0)

class YBakeTargetGlobalSettings(bpy.types.PropertyGroup, BaseBakeTargetGlobalSettings):
    pass

def get_bake_target_uv_name(bt):
    yp = bt.id_data.yp
    return yp.bake_target_global_settings.uv_map if bt.bake_settings == 'GLOBAL' else bt.uv_map

def get_global_settings_props():
    all_props = set()
    for parent in BaseBakeTargetGlobalSettings.__mro__:
        if hasattr(parent, "__annotations__"):
            all_props.update(parent.__annotations__.keys())
        
        # Blender 2.7x
        if hasattr(parent, "__dict__"):
            for key, value in parent.__dict__.items():
                # Blender 2.7x properties are stored as specific tuples or internal descriptors
                is_27x_prop = (
                    isinstance(value, tuple) and 
                    hasattr(value, "__name__") and 
                    value.__name__.startswith('Property')
                )
                if is_27x_prop:
                    all_props.add(key)

    return all_props

def get_channel_idx_that_has_no_bake_target_yet(yp, data_type):

    # Check for channel that has no bake target yet
    channel_names = [c.name for c in yp.channels]
    for bt in yp.bake_targets:
        if bt.data_type != data_type: continue
        for letter in rgba_letters:
            btc = getattr(bt, letter)
            if btc.channel_name in channel_names:
                channel_names.remove(btc.channel_name)

    # Use the channel that has no bake target yet
    channel_idx = 0
    if any(channel_names):
        root_ch = yp.channels.get(channel_names[0])
        if root_ch:
            channel_idx = get_channel_index(root_ch)
            channel_idx = str(channel_idx)
    else: channel_idx = '-1'

    return channel_idx

def update_new_bake_target_preset(self, context):
    node = get_active_ypaint_node()
    tree = node.node_tree
    yp = tree.yp

    tree_name = tree.name.replace(get_addon_title() + ' ', '')
    if self.preset == 'BLANK':
        suffix = ' Bake Target'
    elif self.preset == 'ORM':
        suffix = ' ORM'
    elif self.preset == 'DX_NORMAL':
        suffix = ' Normal DirectX'

    if self.data_type == 'VCOL':
        if is_bl_newer_than(3, 2):
            self.name += ' Attribute'
        else: self.name += ' VCol'

    self.name = get_unique_name(tree_name + suffix, yp.bake_targets)
    if self.data_type == 'IMAGE':
        self.name = get_unique_name(tree_name + suffix, bpy.data.images)

def update_new_bake_target_channel_idx(self, context):
    node = get_active_ypaint_node()
    tree = node.node_tree
    yp = tree.yp

    if self.channel_idx == '-1':
        update_new_bake_target_preset(self, context)
    else:
        try: root_ch = yp.channels[int(self.channel_idx)]
        except: return

        self.name = tree.name.replace(get_addon_title()+' ','')+' '+root_ch.name

        if self.data_type == 'VCOL':
            if is_bl_newer_than(3, 2):
                self.name += ' Attribute'
            else: self.name += ' VCol'

        self.name = get_unique_name(self.name, yp.bake_targets)
        if self.data_type == 'IMAGE':
            self.name = get_unique_name(self.name, bpy.data.images)

def update_new_bake_target_data_type(self, context):
    node = get_active_ypaint_node()
    tree = node.node_tree
    yp = tree.yp

    self.channel_idx = get_channel_idx_that_has_no_bake_target_yet(yp, self.data_type)

def add_new_channel_bake_target(context, channel, name='', data_type='IMAGE'):
    tree = channel.id_data
    yp = tree.yp

    color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)

    # Get unique name
    if name == '': name = tree.name.replace(get_addon_title() + ' ', '') + channel.name
    name = get_unique_name(name, yp.bake_targets)

    bt = yp.bake_targets.add()
    bt.name = name
    bt.data_type = data_type

    # Set channel names
    bt.r.channel_name = channel.name
    bt.r.subchannel_index = '0'
    bt.g.channel_name = channel.name
    bt.g.subchannel_index = '1'
    bt.b.channel_name = channel.name
    bt.b.subchannel_index = '2'

    if channel == color_ch and alpha_ch:
        bt.a.channel_name = alpha_ch.name

    bt.a.default_value = 1.0

    # Set default props
    if channel.special_type == 'NORMAL':
        bt.fxaa = False

    # Set UV Map
    obj = context.object
    if obj: bt.uv_map = get_default_uv_name(obj, yp)

    return bt

def new_bake_target_channel_items(self, context):
    from . import lib

    items = BaseOperator.channel_items_base(self, context)
    items.append(('-1', 'Custom', '', lib.get_icon('channels'), len(items)))

    return items

def validate_channel_bake_targets(yp):

    validated_chs = []

    # Check if channel has proper bake target
    for ch in yp.channels:
        bt = yp.bake_targets.get(ch.bake_target_name)

        # Bake target found
        if bt:

            # Check for exact channel bake target
            if is_bake_target_using_exact_channel(bt, ch):
                validated_chs.append(ch)

            # Check if the bake target uses non-standard layout
            elif ch.type == 'VALUE' or get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, ch) != -1:
                if ch.type == 'VALUE': index = get_bake_target_subchannel_ids_of_value_channel(bt, ch)
                else: index = get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, ch)
                if index != -1:
                    validated_chs.append(ch)
            else:
                ids = get_bake_target_subchannel_ids_of_rgb_channel(bt, ch)
                if -1 not in ids:
                    validated_chs.append(ch)
            
        # If bake target is not found or not valid
        if ch not in validated_chs:

            # Look for bake target that uses the channel
            for bt in yp.bake_targets:

                # Check for exact channel bake target
                if is_bake_target_using_exact_channel(bt, ch):
                    validated_chs.append(ch)
                    ch.bake_target_name = bt.name
                    break

        if ch not in validated_chs:

            # Check if the bake target uses non-standard layout
            for bt in yp.bake_targets:

                if ch.type == 'VALUE' or get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, ch) != -1:
                    if ch.type == 'VALUE': index = get_bake_target_subchannel_ids_of_value_channel(bt, ch)
                    else: index = get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, ch)
                    if index != -1:
                        validated_chs.append(ch)
                        ch.bake_target_name = bt.name
                        break
                else:
                    ids = get_bake_target_subchannel_ids_of_rgb_channel(bt, ch)
                    if -1 not in ids:
                        validated_chs.append(ch)
                        ch.bake_target_name = bt.name
                        break

    # Set bake target name to blank if there's no proper bake target
    for ch in yp.channels:
        if ch not in validated_chs:
            ch.bake_target_name = ''

    return validated_chs

def check_channel_bake_target_nodes(yp):
    tree = yp.id_data

    need_separate_xyzs = []
    need_combine_xyzs = []
    need_invert_r = []
    need_invert_g = []
    need_invert_b = []
    need_invert_a = []
    uv_map_dict = {}

    # Validate all channel bake targets first
    validated_chs = validate_channel_bake_targets(yp)

    # Check if channel has baked node
    for ch in validated_chs:
        bt = yp.bake_targets.get(ch.bake_target_name)
        baked_node = tree.nodes.get(bt.baked_node) if bt else None
        ids = []

        # Bake target found
        if bt and baked_node:

            # Check for exact channel bake target
            if is_bake_target_using_exact_channel(bt, ch):
                pass

            # Check if the bake target uses non-standard layout
            elif ch.type == 'VALUE' or get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, ch) != -1:
                if ch.type == 'VALUE': index = get_bake_target_subchannel_ids_of_value_channel(bt, ch)
                else: index = get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, ch)
                if index != -1:
                    if index != 3:
                        need_separate_xyzs.append(bt)
                    ids = [index]
            else:
                ids = get_bake_target_subchannel_ids_of_rgb_channel(bt, ch)
                if -1 not in ids:
                    need_separate_xyzs.append(bt)
                    need_combine_xyzs.append(ch)
            
            # Check for invert value
            if len(ids) > 0:
                for index in ids:
                    if index == 0 and bt.r.invert_value: need_invert_r.append(bt)
                    if index == 1 and bt.g.invert_value: need_invert_g.append(bt)
                    if index == 2 and bt.b.invert_value: need_invert_b.append(bt)
                    if index == 3 and bt.a.invert_value: need_invert_a.append(bt)

            # Also need separate_xyz for inverted r, g, or b
            if bt not in need_separate_xyzs and (bt in need_invert_r or bt in need_invert_g or bt in need_invert_b):
                need_separate_xyzs.append(bt)

            # Fill the uv map dictionary
            uv_map_dict[ch.name] = get_bake_target_uv_name(bt)

    # Check necessary bake target nodes
    for bt in yp.bake_targets:
        if bt in need_separate_xyzs:
            separate_xyz = check_new_node(tree, bt, 'separate_xyz', 'ShaderNodeSeparateXYZ')
        else: remove_node(tree, bt, 'separate_xyz')

        if bt in need_invert_r:
            invert_r = check_new_node(tree, bt, 'invert_r', 'ShaderNodeMath', 'Invert R')
            invert_r.operation = 'SUBTRACT'
            invert_r.inputs[0].default_value = 1.0
        else: remove_node(tree, bt, 'invert_r')

        if bt in need_invert_g:
            invert_g = check_new_node(tree, bt, 'invert_g', 'ShaderNodeMath', 'Invert G')
            invert_g.operation = 'SUBTRACT'
            invert_g.inputs[0].default_value = 1.0
        else: remove_node(tree, bt, 'invert_g')

        if bt in need_invert_b:
            invert_b = check_new_node(tree, bt, 'invert_b', 'ShaderNodeMath', 'Invert B')
            invert_b.operation = 'SUBTRACT'
            invert_b.inputs[0].default_value = 1.0
        else: remove_node(tree, bt, 'invert_b')

        if bt in need_invert_a:
            invert_a = check_new_node(tree, bt, 'invert_a', 'ShaderNodeMath', 'Invert A')
            invert_a.operation = 'SUBTRACT'
            invert_a.inputs[0].default_value = 1.0
        else: remove_node(tree, bt, 'invert_a')

    # Check necessary channel nodes
    for ch in yp.channels:
        if ch in need_combine_xyzs:
            baked_combine_xyz = check_new_node(tree, ch, 'baked_combine_xyz', 'ShaderNodeCombineXYZ')
        else: remove_node(tree, ch, 'baked_combine_xyz')

        if ch in validated_chs and ch.special_type == 'NORMAL' and ch.name in uv_map_dict:
            baked_normal = check_new_node(tree, ch, 'baked_normal', 'ShaderNodeNormalMap', 'Baked Normal')
            baked_normal.uv_map = uv_map_dict[ch.name]

            baked_normal_prep = check_new_node(tree, ch, 'baked_normal_prep', 'ShaderNodeGroup', 'Baked Normal Preparation')
            lib_name = lib.NORMAL_MAP_PREP if is_bl_newer_than(2, 80) else lib.NORMAL_MAP_PREP_LEGACY
            if not baked_normal_prep.node_tree or baked_normal_prep.node_tree.name != lib_name:
                baked_normal_prep.node_tree = get_node_tree_lib(lib_name)
        else:
            remove_node(tree, ch, 'baked_normal')
            remove_node(tree, ch, 'baked_normal_prep')

def get_baked_outside_channel_socket_to_use(mat, channel, bt=None, do_connection=True):
    mtree = mat.node_tree
    yp = channel.id_data.yp

    if bt == None:
        bt = yp.bake_targets.get(channel.bake_target_name)
        if bt == None: return None

    ch_soc = None
    baked_node = mtree.nodes.get(bt.baked_node_outside) if bt else None
    if bt and baked_node:
        separate_xyz = mtree.nodes.get(bt.separate_xyz_outside)
        invert_r = mtree.nodes.get(bt.invert_r_outside)
        invert_g = mtree.nodes.get(bt.invert_g_outside)
        invert_b = mtree.nodes.get(bt.invert_b_outside)
        invert_a = mtree.nodes.get(bt.invert_a_outside)

        baked_combine_xyz = mtree.nodes.get(channel.baked_combine_xyz_outside)

        if is_bake_target_using_exact_channel(bt, channel):
            ch_soc = baked_node.outputs['Color']
        elif channel.type == 'VALUE' or get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, channel) != -1:
            if channel.type == 'VALUE': index = get_bake_target_subchannel_ids_of_value_channel(bt, channel)
            else: index = get_bake_target_subchannel_ids_of_rgb_to_bw_channel(bt, channel)
            if index != -1:
                if index == 3:
                    if bt.a.invert_value and invert_a: ch_soc = invert_a.outputs[0]
                    elif baked_node.type == 'TEX_IMAGE': ch_soc = baked_node.outputs[1]
                    elif baked_node.type == 'ATTRIBUTE': ch_soc = baked_node.outputs['Alpha']
                else: 
                    if index == 0 and bt.r.invert_value and invert_r: ch_soc = invert_r.outputs[0]
                    elif index == 1 and bt.g.invert_value and invert_g: ch_soc = invert_g.outputs[0]
                    elif index == 2 and bt.b.invert_value and invert_b: ch_soc = invert_b.outputs[0]
                    elif separate_xyz: ch_soc = separate_xyz.outputs[index]
        else:
            ids = get_bake_target_subchannel_ids_of_rgb_channel(bt, channel)
            if -1 not in ids:
                if separate_xyz and baked_combine_xyz:
                    # Get base socket
                    socs = []
                    for i in range(len(ids)):
                        if ids[i] == 3:
                            if baked_node.type == 'TEX_IMAGE': socs.append(baked_node.outputs[1])
                            elif baked_node.type == 'ATTRIBUTE': socs.append(baked_node.outputs['Alpha'])
                        else: socs.append(separate_xyz.outputs[ids[i]])

                    # Check for inverted value
                    for i, index in enumerate(ids):
                        if index == 0 and bt.r.invert_value and invert_r: socs[i] = invert_r.outputs[0]
                        elif index == 1 and bt.g.invert_value and invert_g: socs[i] = invert_g.outputs[0]
                        elif index == 2 and bt.b.invert_value and invert_b: socs[i] = invert_b.outputs[0]
                        elif index == 3 and bt.a.invert_value and invert_a: socs[i] = invert_a.outputs[0]

                    # Connect to combine xyz
                    if do_connection:
                        for i, soc in enumerate(socs):
                            mtree.links.new(soc, baked_combine_xyz.inputs[i])

                    ch_soc = baked_combine_xyz.outputs[0]

    if ch_soc:

        if channel.special_type == 'NORMAL':
            baked_normal = mtree.nodes.get(channel.baked_normal_outside)
            if baked_normal:
                if do_connection:
                    mtree.links.new(ch_soc, baked_normal.inputs[1])
                ch_soc = baked_normal.outputs[0]

        if channel.special_type == 'ALPHA':
            end_round = mtree.nodes.get(channel.end_round_outside)
            if end_round:
                if do_connection:
                    mtree.links.new(ch_soc, end_round.inputs[0])
                ch_soc = end_round.outputs[0]

    return ch_soc

def set_channel_active_bake_target(root_ch, bake_target_name):
    tree = root_ch.id_data
    yp = tree.yp

    # Get color and alpha channel pair
    color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)

    # Get bake target
    bt = yp.bake_targets.get(bake_target_name)

    # Rename channel bake target name
    do_reconnect = False
    #is_paired = False
    if root_ch.bake_target_name != bake_target_name:
        root_ch.bake_target_name = bake_target_name

        # Automatically set paired channel bake target
        if color_ch and alpha_ch:
            if root_ch == color_ch:
                if bt.a.channel_name == alpha_ch.name:
                    alpha_ch.bake_target_name = bake_target_name
                    #is_paired = True
            elif root_ch == alpha_ch:
                if (bt.r.channel_name == color_ch.name and bt.r.subchannel_index == '0' and
                    bt.g.channel_name == color_ch.name and bt.g.subchannel_index == '1' and
                    bt.b.channel_name == color_ch.name and bt.b.subchannel_index == '2'
                ):
                    color_ch.bake_target_name = bake_target_name
                    #is_paired = True

        check_channel_bake_target_nodes(yp)
        #do_reconnect = True
        do_reconnect = yp.use_baked

    # Set image editor image
    image = None
    if bt and bt.data_type == 'IMAGE':
        baked_node = tree.nodes.get(bt.baked_node)
        if baked_node:
            image = baked_node.image
    update_image_editor_image(bpy.context, image)

    # Use baked data
    if yp.use_baked and root_ch.disable_global_baked:
        root_ch.disable_global_baked = False

        #if is_paired:
        #    if root_ch == color_ch and alpha_ch.disable_global_baked: alpha_ch.disable_global_baked = False
        #    if root_ch == alpha_ch and color_ch.disable_global_baked: color_ch.disable_global_baked = False

        if root_ch == color_ch and alpha_ch.disable_global_baked: alpha_ch.disable_global_baked = False
        if root_ch == alpha_ch and color_ch.disable_global_baked: color_ch.disable_global_baked = False

    if do_reconnect:
        reconnect_yp_nodes(tree)
        rearrange_yp_nodes(tree)

        # Refresh enable baked outside
        if yp.enable_baked_outside:
            yp.enable_baked_outside = True

    # Set channel to be an active channel
    #if yp.preview_mode:
    ch_idx = get_channel_index(root_ch)
    yp.preview_mode_channel_index = ch_idx

def refresh_active_channel_bake_target(yp):
    tree = yp.id_data
    try: root_ch = yp.channels[yp.preview_mode_channel_index]
    except: return

    # Get bake target
    bt = yp.bake_targets.get(root_ch.bake_target_name)

    # Set image editor image
    image = None
    if bt and bt.data_type == 'IMAGE':
        baked_node = tree.nodes.get(bt.baked_node)
        if baked_node:
            image = baked_node.image
    update_image_editor_image(bpy.context, image)

    # Update preview mode nodes by reselecting the channel index
    if yp.preview_mode:
        yp.preview_mode_channel_index = yp.preview_mode_channel_index

class YSetChannelActiveBakeTarget(bpy.types.Operator):
    bl_idname = "wm.y_set_channel_active_bake_target"
    bl_label = "Set Channel Active Bake Target"
    bl_description = "Set channel active bake target"
    bl_options = {'UNDO'}

    bake_target_name : StringProperty(
        name = 'Bake Target Name',
        description = 'Bake target name to use as baked channel',
        default = ''
    )

    @classmethod
    def poll(cls, context):
        return get_active_ypaint_node()
    
    def execute(self, context):
        set_channel_active_bake_target(context.channel, self.bake_target_name)
        return {'FINISHED'}

class YToggleChannelUseBaked(bpy.types.Operator):
    bl_idname = "wm.y_toggle_channel_use_baked"
    bl_label = "Toggle Channel Use Baked"
    bl_description = "Toggle channel use baked"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return get_active_ypaint_node()

    def execute(self, context):

        root_ch = context.channel
        tree = root_ch.id_data
        yp = tree.yp

        # Get color and alpha channel pair
        color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)

        root_ch.disable_global_baked = not root_ch.disable_global_baked

        pair_channel = None
        if root_ch == color_ch:
            pair_channel = alpha_ch
        elif root_ch == alpha_ch:
            pair_channel = color_ch

        if pair_channel and pair_channel.disable_global_baked != root_ch.disable_global_baked:
            pair_channel.disable_global_baked = root_ch.disable_global_baked

        # Set channel to be an active channel
        #if yp.preview_mode:
        ch_idx = get_channel_index(root_ch)
        yp.preview_mode_channel_index = ch_idx

        return {'FINISHED'}

def update_new_channel_bake_target_data_type(self, context):

    node = get_active_ypaint_node()
    if not node: return

    tree = node.node_tree
    yp = tree.yp
    try: channel = yp.channels[yp.active_channel_index]
    except: return

    tree_name = tree.name.replace(get_addon_title() + ' ', '')
    self.name = tree_name + ' ' + channel.name

    if is_bl_newer_than(3, 2):
        extra_name = ' Attribute'
    else: extra_name = ' VCol'

    if self.data_type == 'VCOL':
        self.name += extra_name

    self.name = get_unique_name(self.name, yp.bake_targets)

class YNewChannelBakeTarget(bpy.types.Operator):
    bl_idname = "wm.y_new_channel_bake_target"
    bl_label = "New Channel Bake Target"
    bl_description = "New bake target"
    bl_options = {'UNDO'}

    name : StringProperty(
        name = 'New Bake Target Name',
        description = 'New bake target name',
        default = ''
    )

    data_type : EnumProperty(
        name = 'Bake Target Data Type',
        description = 'Bake target data type',
        items = (
            ('IMAGE', 'Image', '', 'IMAGE_DATA', 0),
            ('VCOL', get_vertex_color_label(), '', 'GROUP_VCOL', 1),
        ),
        default = 'IMAGE',
        update = update_new_channel_bake_target_data_type
    )

    @classmethod
    def poll(cls, context):
        return get_active_ypaint_node()

    def invoke(self, context, event):
        channel = context.channel
        self.channel = channel
        tree = channel.id_data
        yp = tree.yp

        #tree_name = tree.name.replace(get_addon_title() + ' ', '')
        #self.name = get_unique_name(tree_name + ' ' + channel.name, yp.bake_targets)
        update_new_channel_bake_target_data_type(self, context)

        return context.window_manager.invoke_props_dialog(self, width=300)
    
    def draw(self, context):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp

        row = split_layout(self.layout, 0.3)

        col = row.column(align=False)
        col.label(text='Name:')
        col.label(text='Type:')

        col = row.column(align=False)
        col.prop(self, 'name', text='')
        rrow = col.row(align=True)
        rrow.prop(self, 'data_type', expand=True) #, text='')

    def execute(self, context):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp
        channel = self.channel

        # Add new bake target
        bt = add_new_channel_bake_target(context, channel, self.name, self.data_type)

        # Set channel bake target name
        channel.bake_target_name = bt.name

        # Set active bake target
        yp.active_bake_target_index = len(yp.bake_targets)-1

        # Refresh UI
        wm = context.window_manager
        ypui = wm.ypui
        ypui.bake_target_ui.expand_content = False
        ypui.need_update = True
        
        # Update panel
        context.area.tag_redraw()

        return {'FINISHED'}

class YNewBakeTarget(bpy.types.Operator):
    bl_idname = "wm.y_new_bake_target"
    bl_label = "New Bake Target"
    bl_description = "New bake target"
    bl_options = {'REGISTER', 'UNDO'}

    name : StringProperty(
        name = 'New Bake Target Name',
        description = 'New bake target name',
        default = ''
    )

    channel_idx : EnumProperty(
        name = 'Channel',
        description = 'Channel of new layer, can be changed later',
        items = new_bake_target_channel_items,
        update = update_new_bake_target_channel_idx
    )

    preset : EnumProperty(
        name = 'Bake Target Preset',
        description = 'Customm bake target preset',
        items = (
            ('BLANK', 'Blank', ''),
            ('ORM', 'GLTF ORM', ''),
            ('DX_NORMAL', 'DirectX Normal', ''),
        ),
        default = 'BLANK',
        update = update_new_bake_target_preset
    )

    hdr : BoolProperty(
        name = '32-bit Float',
        description = 'Use 32-bit float image',
        default = False
    )

    data_type : EnumProperty(
        name = 'Bake Target Data Type',
        description = 'Bake target data type',
        items = (
            ('IMAGE', 'Image', '', 'IMAGE_DATA', 0),
            ('VCOL', get_vertex_color_label(), '', 'GROUP_VCOL', 1),
        ),
        default = 'IMAGE',
        update = update_new_bake_target_data_type
    )

    @classmethod
    def poll(cls, context):
        return get_active_ypaint_node()

    def invoke(self, context, event):
        node = get_active_ypaint_node()
        tree = node.node_tree
        yp = tree.yp

        # Get channel index that has no bake target yet
        self.channel_idx = get_channel_idx_that_has_no_bake_target_yet(yp, self.data_type)

        # Update name for the first time
        if self.channel_idx == '-1':
            update_new_bake_target_preset(self, context)
        else: update_new_bake_target_channel_idx(self, context)

        return context.window_manager.invoke_props_dialog(self, width=300)

    def draw(self, context):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp

        split_val = 0.3
        layout = self.layout.column()

        row = split_layout(layout, split_val)
        right_aligned_label(row, 'Name:')
        row.prop(self, 'name', text='')

        if is_bl_newer_than(2, 92):
            row = split_layout(layout, split_val)
            right_aligned_label(row, 'Type:')
            rrow = row.row(align=True)
            rrow.prop(self, 'data_type', expand=True)

        row = split_layout(layout, split_val)
        right_aligned_label(row, 'Channel:')
        row.prop(self, 'channel_idx', text='')

        if self.channel_idx == '-1':
            row = split_layout(layout, split_val)
            right_aligned_label(row, 'Preset:')
            row.prop(self, 'preset', text='')

        if self.data_type == 'IMAGE':
            row = split_layout(layout, split_val)
            row.label(text='')
            row.prop(self, 'hdr')

        # Check for the already available bake target
        if not self.channel_idx == '-1':
            try: root_ch = yp.channels[int(self.channel_idx)]
            except: root_ch = None

            if root_ch:
                bt_found = False

                for bt in yp.bake_targets:
                    if bt.data_type != self.data_type: continue
                    if is_bake_target_using_exact_channel(bt, root_ch):
                        bt_found = True
                        break

                if bt_found:
                    self.layout.label(text=root_ch.name+' channel bake target already exists!', icon='ERROR')

    def execute(self, context):
        wm = context.window_manager
        node = get_active_ypaint_node()
        yp = node.node_tree.yp
        ypui = wm.ypui

        root_ch = None
        if not self.channel_idx == '-1':
            try: root_ch = yp.channels[int(self.channel_idx)]
            except: return {'CANCELLED'}

        bt = yp.bake_targets.add()
        bt.name = get_unique_name(self.name, yp.bake_targets)
        bt.hdr = self.hdr
        bt.a.default_value = 1.0
        bt.data_type = self.data_type

        bt.uv_map = get_active_render_uv(context.object)

        if root_ch:
            color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)

            for i, letter in enumerate(rgba_letters):
                btc = getattr(bt, letter)
                if btc: 
                    if letter == 'a':
                        if root_ch == color_ch and alpha_ch:
                            btc.channel_name = alpha_ch.name
                    else:
                        btc.channel_name = root_ch.name
                        if root_ch.type != 'VALUE':
                            btc.subchannel_index = str(i)
        else:
            if self.preset == 'ORM':
                for ch in yp.channels:
                    if ch.name in {'Ambient Occlusion', 'AO'}:
                        bt.r.channel_name = ch.name
                        bt.r.subchannel_index = '3'
                    elif ch.name in {'Roughness', 'R'}:
                        bt.g.channel_name = ch.name
                    elif ch.name in {'Metallic', 'Metalness', 'M'}:
                        bt.b.channel_name = ch.name
                    bt.r.default_value = 1.0

            elif self.preset == 'DX_NORMAL':
                for ch in yp.channels:
                    if ch.special_type == 'NORMAL':
                        bt.r.channel_name = ch.name
                        bt.g.channel_name = ch.name
                        bt.b.channel_name = ch.name

                        bt.r.subchannel_index = '0'
                        bt.g.subchannel_index = '1'
                        bt.b.subchannel_index = '2'

                        bt.g.invert_value = True

        yp.active_bake_target_index = len(yp.bake_targets)-1

        bt.expand_content = self.channel_idx == '-1'
        ypui.need_update = True
        #wm.yptimer.time = str(time.time())
        
        # Update panel
        context.area.tag_redraw()

        return {'FINISHED'}

class YRemoveBakeTarget(bpy.types.Operator):
    bl_idname = "wm.y_remove_bake_target"
    bl_label = "Remove Bake Target"
    bl_description = "Remove bake target"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return get_active_ypaint_node()

    def invoke(self, context, event):
        node = get_active_ypaint_node()
        tree = node.node_tree
        yp = tree.yp
        self.bake_target = context.bake_target

        try: bt = self.bake_target
        except: bt = None

        # Check if the bake target is the only bake target used for a channel
        if bt:
            for ch in yp.channels:
                if ch.bake_target_name == bt.name:
                    return context.window_manager.invoke_props_dialog(self, width=400)

        return self.execute(context)
    
    def draw(self, context):
        node = get_active_ypaint_node()
        tree = node.node_tree
        yp = tree.yp

        try: bt = self.bake_target
        except: bt = None

        ch_name = ''
        bt_name = ''
        if bt:
            bt_name = bt.name
            for ch in yp.channels:
                if ch.bake_target_name == bt.name:
                    ch_name = ch.name
                    break

        col = self.layout.column()
        col.alert = True

        col.label(text='\''+bt_name+'\' is the active bake target for \''+ch_name+'\' channel', icon='ERROR')
        col.alert = False
        col.label(text='Are you sure you want to delete it?', icon='BLANK1')

    def execute(self, context):
        node = get_active_ypaint_node()
        tree = node.node_tree
        yp = tree.yp

        try: bt = self.bake_target
        except: return {'CANCELLED'}

        ori_use_baked = yp.use_baked
        if yp.use_baked and yp.enable_baked_outside:
            yp.use_baked = False
            ori_use_baked = True

        # Remove related nodes
        remove_node(tree, bt, 'baked_node')
        remove_node(tree, bt, 'max_value_node')
        remove_node(tree, bt, 'separate_xyz')
        remove_node(tree, bt, 'invert_r')
        remove_node(tree, bt, 'invert_g')
        remove_node(tree, bt, 'invert_b')
        remove_node(tree, bt, 'invert_a')

        # Remove bake target
        yp.bake_targets.remove(yp.active_bake_target_index)

        if yp.active_bake_target_index >= len(yp.bake_targets):
            yp.active_bake_target_index = len(yp.bake_targets)-1

        # Validate bake targets
        check_channel_bake_target_nodes(yp)

        if yp.use_baked != ori_use_baked:
            yp.use_baked = True
        else:
            # Reconnect
            reconnect_yp_nodes(tree)
            rearrange_yp_nodes(tree)

        # Update panel
        context.area.tag_redraw()

        return {'FINISHED'}

class YCopyBakeTarget(bpy.types.Operator):
    bl_idname = "wm.y_copy_bake_target"
    bl_label = "Copy Bake Target"
    bl_description = "Copy Bake Target"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        node = get_active_ypaint_node()
        if not node: return False

        group_tree = node.node_tree
        yp = group_tree.yp
        
        return context.object and len(yp.bake_targets) > 0 and yp.active_bake_target_index >= 0 

    def execute(self, context):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp
        wmp = context.window_manager.ypprops

        bt = yp.bake_targets[yp.active_bake_target_index]

        wmp.clipboard_bake_target.clear()
        cbt = wmp.clipboard_bake_target.add()

        cbt.name = bt.name
        cbt.hdr = bt.hdr
        cbt.data_type = bt.data_type
        
        cbt.r.channel_name = bt.r.channel_name
        cbt.r.subchannel_index = bt.r.subchannel_index
        cbt.r.default_value = bt.r.default_value
        cbt.r.normal_type = bt.r.normal_type
        cbt.r.invert_value = bt.r.invert_value

        cbt.g.channel_name = bt.g.channel_name
        cbt.g.subchannel_index = bt.g.subchannel_index
        cbt.g.default_value = bt.g.default_value
        cbt.g.normal_type = bt.g.normal_type
        cbt.g.invert_value = bt.g.invert_value

        cbt.b.channel_name = bt.b.channel_name
        cbt.b.subchannel_index = bt.b.subchannel_index
        cbt.b.default_value = bt.b.default_value
        cbt.b.normal_type = bt.b.normal_type
        cbt.b.invert_value = bt.b.invert_value

        cbt.a.channel_name = bt.a.channel_name
        cbt.a.subchannel_index = bt.a.subchannel_index
        cbt.a.default_value = bt.a.default_value
        cbt.a.normal_type = bt.a.normal_type
        cbt.a.invert_value = bt.a.invert_value

        return {'FINISHED'}

class YMoveBakeTarget(bpy.types.Operator):
    bl_idname = "wm.y_move_bake_target"
    bl_label = "Move Bake Target"
    bl_description = "Move bake target"
    bl_options = {'REGISTER', 'UNDO'}

    direction : EnumProperty(
        name = 'Direction',
        items = (
            ('UP', 'Up', ''),
            ('DOWN', 'Down', ''),
        ),
        default = 'UP'
    )

    @classmethod
    def poll(cls, context):
        node = get_active_ypaint_node()
        if not node: return False

        yp = node.node_tree.yp
        return context.object and len(yp.bake_targets) > 0 and yp.active_bake_target_index >= 0

    def execute(self, context):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp

        index = yp.active_bake_target_index
        if index < 0 or index >= len(yp.bake_targets):
            return {'CANCELLED'}

        if self.direction == 'UP':
            new_index = index - 1
        else:
            new_index = index + 1

        if new_index < 0 or new_index >= len(yp.bake_targets):
            return {'CANCELLED'}

        yp.bake_targets.move(index, new_index)
        yp.active_bake_target_index = new_index

        context.area.tag_redraw()
        return {'FINISHED'}

class YPasteBakeTarget(bpy.types.Operator):
    bl_idname = "wm.y_paste_bake_target"
    bl_label = "Paste Bake Target As New"
    bl_description = "Paste Bake Target"
    bl_options = {'UNDO'}

    paste_as_new : BoolProperty(
        name = 'Paste As New Bake Target',
        default = True
    )

    @classmethod
    def poll(cls, context):
        node = get_active_ypaint_node()

        wmp = context.window_manager.ypprops
        has_clipboard = len(wmp.clipboard_bake_target) > 0

        return context.object and node and has_clipboard

    def execute(self, context):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp
        wmp = context.window_manager.ypprops

        if not self.paste_as_new and (yp.active_bake_target_index < 0 or yp.active_bake_target_index >= len(yp.bake_targets) or len(yp.bake_targets) == 0):
            self.report({'ERROR'}, "Cannot paste values, no bake target selected")
            return {'CANCELLED'}

        cbt = wmp.clipboard_bake_target[0]

        if self.paste_as_new:
            name = get_unique_name(cbt.name, yp.bake_targets)
            bt = yp.bake_targets.add()
            bt.name = name
        else:
            bt = yp.bake_targets[yp.active_bake_target_index]
            
        bt.hdr = cbt.hdr
        bt.data_type = cbt.data_type
        
        bt.r.channel_name = cbt.r.channel_name
        bt.r.subchannel_index = cbt.r.subchannel_index
        bt.r.default_value = cbt.r.default_value
        bt.r.normal_type = cbt.r.normal_type
        bt.r.invert_value = cbt.r.invert_value

        bt.g.channel_name = cbt.g.channel_name
        bt.g.subchannel_index = cbt.g.subchannel_index
        bt.g.default_value = cbt.g.default_value
        bt.g.normal_type = cbt.g.normal_type
        bt.g.invert_value = cbt.g.invert_value

        bt.b.channel_name = cbt.b.channel_name
        bt.b.subchannel_index = cbt.b.subchannel_index
        bt.b.default_value = cbt.b.default_value
        bt.b.normal_type = cbt.b.normal_type
        bt.b.invert_value = cbt.b.invert_value

        bt.a.channel_name = cbt.a.channel_name
        bt.a.subchannel_index = cbt.a.subchannel_index
        bt.a.default_value = cbt.a.default_value
        bt.a.normal_type = cbt.a.normal_type
        bt.a.invert_value = cbt.a.invert_value

        return {'FINISHED'}

classes = (
    YNewBakeTarget,
    YNewChannelBakeTarget,
    YRemoveBakeTarget,
    YBakeTargetChannel,
    YBakeTarget,
    YBakeTargetGlobalSettings,
    YCopyBakeTarget,
    YPasteBakeTarget,
    YMoveBakeTarget,
    YSetChannelActiveBakeTarget,
    YToggleChannelUseBaked,
)

def register():
    for cls in classes: bpy.utils.register_class(cls)

def unregister():
    for cls in classes: bpy.utils.unregister_class(cls)
