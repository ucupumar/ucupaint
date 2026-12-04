import bpy, time
from .common import *
from .subtree import *
from .lib import *
from mathutils import *
from bpy.app.handlers import persistent
from .node_arrangements import *
from .node_connections import *
from .input_outputs import *
from . import Bake, ListItem, modifier_common, modifier_common, channel_common, layer_common, BakeTarget, displacement_common

def flip_tangent_sign():
    meshes = []

    for obj in bpy.data.objects:
        if obj.type == 'MESH' and obj.data not in meshes:
            meshes.append(obj.data)
            for vc in get_vertex_colors(obj):
                if vc.name.startswith(TANGENT_SIGN_PREFIX):

                    i = 0
                    for poly in obj.data.polygons:
                        for idx in poly.loop_indices:
                            vert = obj.data.loops[idx]
                            col = vc.data[i].color
                            if is_bl_newer_than(2, 80):
                                vc.data[i].color = (1.0-col[0], 1.0-col[1], 1.0-col[2], 1.0)
                            else: vc.data[i].color = (1.0-col[0], 1.0-col[1], 1.0-col[2])
                            i += 1

def get_lib_revision(tree):
    rev = tree.nodes.get('revision')

    # Check lib tree revision
    if rev:
        m = re.match(r'.*(\d)', rev.label)
        try: revision = int(m.group(1))
        except: revision = 0
    else: revision = 0

    return revision

def convert_mix_nodes(tree):
    for n in tree.nodes:
        if n.bl_idname == 'ShaderNodeMixRGB':
            nn = simple_new_mix_node(tree)
            name = n.name

            inp = n.inputs[0]
            for l in inp.links:
                create_link(tree, l.from_socket, nn.inputs[0])
            nn.inputs[0].default_value = inp.default_value

            inp = n.inputs[1]
            for l in inp.links:
                create_link(tree, l.from_socket, nn.inputs[6])
            nn.inputs[6].default_value = inp.default_value

            inp = n.inputs[2]
            for l in inp.links:
                create_link(tree, l.from_socket, nn.inputs[7])
            nn.inputs[7].default_value = inp.default_value

            outp = n.outputs[0]
            for l in outp.links:
                create_link(tree, nn.outputs[2], l.to_socket)

            nn.location = n.location
            nn.label = n.label
            nn.blend_type = n.blend_type
            nn.clamp_result = n.use_clamp
            nn.parent = n.parent

            simple_remove_node(tree, n)
            nn.name = name

        elif n.type == 'GROUP' and n.node_tree:
            convert_mix_nodes(n.node_tree)

def remove_tangent_sign_vcols(objs=None):
    if not objs: objs = bpy.data.objects

    for ob in objs:
        vcols = get_vertex_colors(ob)
        for vcol in reversed(vcols):
            if vcol.name.startswith(TANGENT_SIGN_PREFIX):
                print('INFO:', get_vertex_color_label(10)+'"' + vcol.name + '" in', ob.name, 'is deleted!')
                vcols.remove(vcol)

def update_tangent_process(tree, lib_name):

    node_groups = []

    for node in tree.nodes:
        if node.type == 'GROUP' and node.node_tree and node.node_tree.name.startswith(TANGENT_PROCESS):
            node_groups.append(node)

    for ng in node_groups:

        # Remember original tree
        ori_tree = ng.node_tree

        # Duplicate lib tree
        ng.node_tree = get_node_tree_lib(lib_name)
        duplicate_lib_node_tree(ng)

        print('INFO:', ori_tree.name, 'is replaced by', ng.node_tree.name + '!')

        # Copy some nodes inside
        for n in ng.node_tree.nodes:
            if n.name.startswith('_'):
                # Try to get the node on original tree
                ori_n = ori_tree.nodes.get(n.name)
                if ori_n: 
                    copy_node_props(ori_n, n)
                    # There's need to manually copy uv_map prop because the node type can be different
                    if hasattr(ori_n, 'uv_map') and hasattr(n, 'uv_map'):
                        n.uv_map = ori_n.uv_map

        # Delete original tree
        remove_datablock(bpy.data.node_groups, ori_tree)

        # Create info frames
        create_info_nodes(ng.node_tree)

def check_list_items_then_refresh(yp):
    if len(yp.list_items) == 0 and len(yp.layers) > 0:
        ListItem.refresh_list_items(yp)

        # Override default value is now a factor prop, reenabling override can reset the prop
        for layer in yp.layers:
            for i, ch in enumerate(layer.channels):
                root_ch = yp.channels[i]
                if ch.override and ch.override_type == 'DEFAULT' and root_ch.type == 'VALUE':
                    ch.override = False
                    ch.override = True

def update_bake_info_baked_entity_props(yp):

    entities = []
    bis = []
    images = []

    for layer in yp.layers:
        source = get_layer_source(layer, get_baked=True)
        if source and source.image:
            image = source.image
            if not image.yia.is_image_atlas and not image.yua.is_udim_atlas:
                entities.append(layer)
                bis.append(image.y_bake_info)
                images.append(image)

            else:
                if image.yia.is_image_atlas:
                    segment = image.yia.segments.get(layer.baked_segment_name)
                elif image.yua.is_udim_atlas: 
                    segment = image.yua.segments.get(layer.baked_segment_name)
                else: segment = None

                if segment: 
                    entities.append(layer)
                    bis.append(segment.bake_info)
                    images.append(image)

        for mask in layer.masks:
            source = get_mask_source(mask, get_baked=True)
            if source and source.image:
                image = source.image
                if not image.yia.is_image_atlas and not image.yua.is_udim_atlas:
                    entities.append(mask)
                    bis.append(image.y_bake_info)
                    images.append(image)

                else:
                    if image.yia.is_image_atlas:
                        segment = image.yia.segments.get(mask.baked_segment_name)
                    elif image.yua.is_udim_atlas: 
                        segment = image.yua.segments.get(mask.baked_segment_name)
                    else: segment = None

                    if segment:
                        entities.append(mask)
                        bis.append(segment.bake_info)
                        images.append(image)

    for i, entity in enumerate(entities):
        bi = bis[i]
        image = images[i]

        if not bi.is_baked_entity:
            bi.is_baked_entity = True
            print('INFO: Image '+image.name+' is marked as baked entity image!')

        if bi.baked_entity_type != entity.type:
            bi.baked_entity_type = entity.type
            print('INFO: Image '+image.name+' is updated with baked entity type info!')

        if entity.type == 'AO':
            osource = get_entity_source(entity)
            bi.bake_type = 'AO'
            bi.ao_distance = get_entity_prop_value(entity, 'ao_distance')
            bi.only_local = osource.only_local

        elif entity.type == 'EDGE_DETECT':
            bi.bake_type = 'BEVEL_MASK'
            bi.bevel_radius = get_entity_prop_value(entity, 'edge_detect_radius')

def update_bake_info_use_cages(yp):

    images = get_yp_images(yp)

    for i, image in enumerate(images):
        bi = image.y_bake_info

        if bi.is_baked and bi.bake_type.startswith('OTHER_OBJECT_'):
            if bi.cage_object_name != '':
                bi.use_cage = True

def create_bake_target_from_channel(ch, baked_node=None, use_vcol=False, bt_name='', rename_image=True):
    tree = ch.id_data
    yp = tree.yp

    baked_image = None

    # Get baked node
    if use_vcol:
        baked_node = tree.nodes.get(ch.baked_vcol)
        bt_name = baked_node.attribute_name if baked_node else ''
        ch.baked_vcol = ''
    else:
        if baked_node == None:
            baked_node = tree.nodes.get(ch.baked)
            ch.baked = ''

        if baked_node and baked_node.image:
            baked_image = baked_node.image

    if baked_image and rename_image:
        new_image_name = baked_image.name.replace(get_addon_title()+' ', '')
        new_image_name = new_image_name.replace('Normal Displacement', 'Height')
        new_image_name = get_unique_name(new_image_name, bpy.data.images)
        baked_image.name = new_image_name

    # Create bake target name
    if bt_name == '':
        bt_name = baked_image.name if baked_image else yp.id_data.name+' '+ch.name

        if use_vcol:
            if is_bl_newer_than(3, 2):
                bt_name += ' Attribute'
            else: bt_name += ' VCol'

    bt_name = bt_name.replace(get_addon_title()+' ', '')
    bt_name = get_unique_name(bt_name, yp.bake_targets)

    bt = yp.bake_targets.add()
    bt.name = bt_name

    bt.r.channel_name = ch.name
    bt.r.subchannel_index = '0'

    bt.g.channel_name = ch.name
    bt.g.subchannel_index = '1'

    bt.b.channel_name = ch.name
    bt.b.subchannel_index = '2'

    bt.a.default_value = 1.0

    bt.data_type = 'IMAGE' if not use_vcol else 'VCOL'

    # Avoid checking UDIM when setting uv map
    ori_halt_update = yp.halt_update
    yp.halt_update = True
    bt.uv_map = yp.baked_uv_name
    yp.halt_update = ori_halt_update

    if baked_node:
        bt.baked_node = baked_node.name

    # Copy bake info to bake target
    if baked_image:
        bi = baked_image.y_bake_info
        for attr in dir(bt):
            if attr in {'name', 'rna_type'}: continue
            if attr.startswith('__'): continue
            if attr.startswith('bl_'): continue
            if attr in dir(bi):
                try: setattr(self, attr, getattr(bi, attr))
                except: pass

        bt.use_float = baked_image.is_float
        bt.width = baked_image.size[0]
        bt.height = baked_image.size[1]

        if bt.width == bt.height and bt.width in {512, 1024, 2048, 4096}:
            bt.use_custom_resolution = False
            bt.image_resolution = str(bt.width)
        else:
            bt.use_custom_resolution = True
    else:
        # Set some default props
        bt.fxaa = ch.special_type != 'NORMAL'
        bt.denoise = False

    # Make sure height bake target uses cubic by default
    if ch.special_type == 'HEIGHT':
        bt.interpolation = 'Cubic' if not baked_node else baked_node.interpolation

    return bt

def switch_frame(source_frame, dest_frame, tree):
    for n in tree.nodes:
        if n.parent == source_frame:
            n.parent = dest_frame

    tree.nodes.remove(source_frame)

def update_yp_tree(tree):
    cur_version = get_current_version_str()
    yp = tree.yp

    updated_to_tangent_process_300 = False
    updated_to_yp_200_displacement = False

    # SECTION I: Update based on yp version

    ## EARLY UPDATE
    # NOTE: These update should happen earlier since it affects how the node connections

    # Version 2.3.2 has ramp modifier affect option
    if version_tuple(yp.version) < (2, 3, 2):
        yp.halt_update = True

        for ch in yp.channels:
            for mod in ch.modifiers:
                if mod.type == 'COLOR_RAMP':
                    mod.affect_alpha = True

        for layer in yp.layers:
            for mod in layer.modifiers:
                if mod.type == 'COLOR_RAMP':
                    mod.affect_alpha = True

            for ch in layer.channels:
                for mod in ch.modifiers:
                    if mod.type == 'COLOR_RAMP':
                        mod.affect_alpha = True

                for mod in ch.modifiers_1:
                    if mod.type == 'COLOR_RAMP':
                        mod.affect_alpha = True

        yp.halt_update = False

    # Version 2.3.3 has new vdisp_blend node
    if version_tuple(yp.version) < (2, 3, 3):
        height_root_ch = get_root_height_channel(yp)
        if height_root_ch:
            for layer in yp.layers:
                height_ch = get_height_channel(layer)
                if height_ch:
                    # Convert standard blend node to vdisp_blend
                    if height_ch.normal_map_type == 'VECTOR_DISPLACEMENT_MAP' and layer.type != 'GROUP':
                        height_ch.vdisp_blend = height_ch.blend
                        height_ch.blend = ''
                        layer_tree = get_tree(layer)
                        if layer_tree:
                            vdisp_blend = layer_tree.nodes.get(height_ch.vdisp_blend)
                            if vdisp_blend: vdisp_blend.label = 'VDisp Blend'

    # Version 2.4.0 has flexible layer modifier group nodes
    if version_tuple(yp.version) < (2, 4, 0):
        for layer in yp.layers:
            if layer.mod_group != '':
                mg = layer.mod_groups.add()
                mg.name = layer.mod_group
            
            if layer.mod_group_1 != '':
                mg = layer.mod_groups.add()
                mg.name = layer.mod_group_1

    ## LATER UPDATE
    # NOTE: These updates probably can be run after the above

    # Version 0.9.1 and above will fix wrong bake type stored on images bake type
    if version_tuple(yp.version) < (0, 9, 1):
        #print(cur_version)
        for layer in yp.layers:
            if layer.type == 'IMAGE':
                source = get_layer_source(layer)

                if source.image and source.image.y_bake_info.is_baked:
                    #print(source.image)
                    for type_name, label in bake_type_suffixes.items():
                        if label in source.image.name and source.image.y_bake_info.bake_type != type_name:
                            source.image.y_bake_info.bake_type = type_name
                            print('INFO: Bake type of', source.image.name, 'is fixed by setting it to', label + '!')

    # Version 0.9.2 and above will move mapping outside source group
    if version_tuple(yp.version) < (0, 9, 2):

        for layer in yp.layers:
            ltree = get_tree(layer)

            mapping_replaced = False

            # Move layer mapping
            if layer.source_group != '':
                group = ltree.nodes.get(layer.source_group)
                if group:
                    mapping_ref = group.node_tree.nodes.get(layer.mapping)
                    if mapping_ref:
                        mapping = new_node(ltree, layer, 'mapping', 'ShaderNodeMapping')
                        copy_node_props(mapping_ref, mapping)
                        group.node_tree.nodes.remove(mapping_ref)
                        set_uv_neighbor_resolution(layer) #, mapping=mapping)
                        mapping_replaced = True
                        print('INFO: Mapping of', layer.name, 'is moved out!')

            # Move mask mapping
            for mask in layer.masks:
                if mask.group_node != '':
                    group = ltree.nodes.get(mask.group_node)
                    if group:
                        mapping_ref = group.node_tree.nodes.get(mask.mapping)
                        if mapping_ref:
                            mapping = new_node(ltree, mask, 'mapping', 'ShaderNodeMapping')
                            copy_node_props(mapping_ref, mapping)
                            group.node_tree.nodes.remove(mapping_ref)
                            set_uv_neighbor_resolution(mask) #, mapping=mapping)
                            mapping_replaced = True
                            print('INFO: Mapping of', mask.name, 'is moved out!')

            if mapping_replaced:
                reconnect_layer_nodes(layer)
                rearrange_layer_nodes(layer)

    # Version 0.9.3 and above will replace override color modifier with newer override system
    if version_tuple(yp.version) < (0, 9, 3):

        for layer in yp.layers:
            for i, ch in enumerate(layer.channels):
                root_ch = yp.channels[i]
                mod_ids = []
                multp_ids = []
                for j, mod in enumerate(ch.modifiers):
                    if mod.type == 'OVERRIDE_COLOR':
                        mod_ids.append(j)
                    elif mod.type == 'MULTIPLIER':
                        multp_ids.append(j)

                # HACK: Disable multiply modifiers if override color is found because some old blend file has wrong color
                if mod_ids and multp_ids:
                    for j in multp_ids:
                        mod = ch.modifiers[j]
                        mod.enable = False

                for j in reversed(mod_ids):
                    mod = ch.modifiers[j]
                    mtree = get_mod_tree(ch)

                    ch.override = True
                    if root_ch.type == 'VALUE':
                        ch.override_value = mod.oc_val
                    else:
                        ch.override_color = (mod.oc_col[0], mod.oc_col[1], mod.oc_col[2])

                    if ch.override_type != 'DEFAULT':
                        ch.override_type = 'DEFAULT'

                    # Delete the nodes and modifier
                    remove_node(mtree, mod, 'oc')
                    ch.modifiers.remove(j)

                if mod_ids:

                    # Update input value for version 2.0+
                    if version_tuple(cur_version) >= (2, 0, 0):
                        if root_ch.type == 'VALUE':
                            set_entity_prop_value(ch, 'override_value', ch.override_value)
                        else: set_entity_prop_value(ch, 'override_color', ch.override_color)

                    reconnect_layer_nodes(layer)
                    rearrange_layer_nodes(layer)

    # Version 0.9.4 and above will replace multiplier modifier with math modifier
    if version_tuple(yp.version) < (0, 9, 4):

        mods = []
        parents = []
        types = []

        for channel in yp.channels:
            channel_tree = get_mod_tree(channel)
            for mod in channel.modifiers:
                if mod.type == 'MULTIPLIER':
                    mods.append(mod)
                    parents.append(channel)
                    types.append(channel.type)

        for layer in yp.layers:
            layer_tree = get_mod_tree(layer)
            for mod in layer.modifiers:
                if mod.type == 'MULTIPLIER':
                    mods.append(mod)
                    parents.append(layer)
                    types.append('RGB')

            for i, ch in enumerate(layer.channels):
                root_ch = yp.channels[i]
                ch_tree = get_mod_tree(ch)
                for j, mod in enumerate(ch.modifiers):
                    if mod.type == 'MULTIPLIER':
                        mods.append(mod)
                        parents.append(ch)
                        types.append(root_ch.type)

        for i, mod in enumerate(mods):
            parent = parents[i]
            ch_type = types[i]

            mtree = get_mod_tree(parent)

            # Get original values
            r_val = mod.multiplier_r_val
            g_val = mod.multiplier_g_val
            b_val = mod.multiplier_b_val
            a_val = mod.multiplier_a_val
            use_clamp = mod.use_clamp
            multp = mtree.nodes.get(mod.multiplier)
            if multp:
                if 'Clamp' in multp.inputs: use_clamp = multp.inputs['Clamp'].default_value > 0.5
                if 'Multiply R' in multp.inputs: r_val = multp.inputs['Multiply R'].default_value
                if 'Multiply G' in multp.inputs: g_val = multp.inputs['Multiply G'].default_value
                if 'Multiply B' in multp.inputs: b_val = multp.inputs['Multiply B'].default_value
                if 'Multiply A' in multp.inputs: a_val = multp.inputs['Multiply A'].default_value

            mod.name = 'Math'
            mod.type = 'MATH'
            remove_node(mtree, mod, 'multiplier')
            math = new_node(mtree, mod, 'math', 'ShaderNodeGroup', 'Math')

            if ch_type == 'VALUE':
                math.node_tree = get_node_tree_lib(MOD_MATH_VALUE)
            else:
                math.node_tree = get_node_tree_lib(MOD_MATH)
            
            duplicate_lib_node_tree(math)

            mod.affect_alpha = True
            math.node_tree.nodes.get('Mix.A').mute = False

            mod.math_r_val = math.inputs[2].default_value = r_val

            math.node_tree.nodes.get('Math.R').use_clamp = use_clamp
            math.node_tree.nodes.get('Math.A').use_clamp = use_clamp
            if ch_type != 'VALUE':
                mod.math_g_val = math.inputs[3].default_value = g_val
                mod.math_b_val = math.inputs[4].default_value = b_val
                mod.math_a_val = math.inputs[5].default_value = a_val

                math.node_tree.nodes.get('Math.G').use_clamp = use_clamp
                math.node_tree.nodes.get('Math.B').use_clamp = use_clamp
            else:
                mod.math_a_val = math.inputs[3].default_value = a_val

        if mods:
            for layer in yp.layers:
                reconnect_layer_nodes(layer)
                rearrange_layer_nodes(layer)
            reconnect_yp_nodes(tree)
            rearrange_yp_nodes(tree)

    # Version 0.9.5 and above have ability to use vertex color alpha on layer
    if version_tuple(yp.version) < (0, 9, 5):

        for layer in yp.layers:
            # Update vcol layer to use alpha by reconnection
            if layer.type == 'VCOL':

                # Smooth bump channel needs another fake neighbor for alpha
                smooth_bump_ch = get_smooth_bump_channel(layer)
                if smooth_bump_ch and smooth_bump_ch.enable:
                    layer_tree = get_tree(layer)
                    uv_neighbor_1 = replace_new_node(
                        layer_tree, layer, 'uv_neighbor_1', 'ShaderNodeGroup', 'Neighbor UV 1', 
                        NEIGHBOR_FAKE, hard_replace=True
                    )

                reconnect_layer_nodes(layer)
                rearrange_layer_nodes(layer)

    # Version 0.9.8 and above will use sRGB images by default
    if version_tuple(yp.version) < (0, 9, 8):

        for layer in yp.layers:
            if not layer.enable: continue

            image_found = False
            if layer.type == 'IMAGE':

                source = get_layer_source(layer)
                if source and source.image and source.image.users == 1 and not source.image.is_float: 
                    if source.image.colorspace_settings.name != get_srgb_name():
                        source.image.colorspace_settings.name = get_srgb_name()
                        print('INFO:', source.image.name, 'image is now using sRGB!')
                    check_layer_image_linear_node(layer)
                image_found = True

            for ch in layer.channels:
                if not ch.enable or not ch.override: continue

                if ch.override_type == 'IMAGE':

                    source = get_channel_source(ch)
                    if source and source.image and source.image.users == 1 and not source.image.is_float:
                        if source.image.colorspace_settings.name != get_srgb_name():
                            source.image.colorspace_settings.name = get_srgb_name()
                            print('INFO:', source.image.name, 'image is now using sRGB!')
                        check_layer_channel_linear_node(ch)
                    image_found = True

            for mask in layer.masks:
                if not mask.enable: continue

                if mask.type == 'IMAGE':
                    source = get_mask_source(mask)
                    if source and source.image and source.image.users == 1 and not source.image.is_float:
                        if source.image.colorspace_settings.name != get_srgb_name():
                            source.image.colorspace_settings.name = get_srgb_name()
                            print('INFO:', source.image.name, 'image is now using sRGB!')
                        check_mask_image_linear_node(mask)
                    image_found = True

            if image_found:
                rearrange_layer_nodes(layer)
                reconnect_layer_nodes(layer)

    # Version 0.9.9 have separate normal and bump override
    if version_tuple(yp.version) < (0, 9, 9):
        for layer in yp.layers:
            for i, ch in enumerate(layer.channels):
                root_ch = yp.channels[i]
                # NOTE: `NORMAL` type is replaced with `VECTOR`
                if root_ch.type == 'VECTOR' and ch.normal_map_type == 'NORMAL_MAP' and ch.override:

                    # Disable override first
                    ch.override = False

                    # Rename pointers
                    ch.cache_1_image = ch.cache_image

                    # Remove previous pointers
                    ch.cache_image = ''

                    # Copy props
                    ch.override_1_type = ch.override_type
                    ch.override_type = 'DEFAULT'

                    # Enable override
                    ch.override_1 = True

                    # Copy active edit
                    ch.active_edit_1 = ch.active_edit

                    print('INFO:', layer.name, root_ch.name, 'now has separate override properties!')

    # Version 1.0.11 will make sure divider alpha node is connected correctly
    if version_tuple(yp.version) < (1, 0, 11):
        for layer in yp.layers:
            if layer.type == 'VCOL':
                # Refresh divider alpha by setting the prop
                layer.divide_rgb_by_alpha = layer.divide_rgb_by_alpha

    # Version 1.2 will have mask inputs
    if version_tuple(yp.version) < (1, 2, 0):
        for layer in yp.layers:
            for mask in layer.masks:
                # NOTE: Source input system changes
                # Voronoi and noise default is using alpha/value input
                #if mask.type in {'VORONOI', 'NOISE'}:
                #    mask.source_input = 'ALPHA'
                pass

    # Version 1.2.4 has voronoi feature prop
    if version_tuple(yp.version) < (1, 2, 4):
        for layer in yp.layers:
            if layer.type == 'VORONOI':
                source = get_layer_source(layer)
                yp.halt_update = True
                layer.voronoi_feature = source.feature
                yp.halt_update = False

            for ch in layer.channels:
                if ch.override_type == 'VORONOI':
                    source = get_channel_source(ch)
                    if source:
                        yp.halt_update = True
                        ch.voronoi_feature = source.feature
                        yp.halt_update = False

                layer_tree = get_tree(layer)
                cache_voronoi = layer_tree.nodes.get(ch.cache_voronoi)
                if cache_voronoi:
                    yp.halt_update = True
                    ch.voronoi_feature = cache_voronoi.feature
                    yp.halt_update = False

            for mask in layer.masks:
                if mask.type == 'VORONOI':
                    source = get_mask_source(mask)
                    yp.halt_update = True
                    mask.voronoi_feature = source.feature
                    yp.halt_update = False

    # Version 1.2.5 fix end normal process
    if version_tuple(yp.version) < (1, 2, 5):
        height_root_ch = get_root_height_channel(yp)
        if height_root_ch:
            check_start_end_root_ch_nodes(tree, height_root_ch)
            reconnect_yp_nodes(tree)
            rearrange_yp_nodes(tree)

            for layer in yp.layers:
                height_ch = get_height_channel(layer)
                if height_ch and height_ch.enable:
                    reconnect_layer_nodes(layer)
                    rearrange_layer_nodes(layer)

    # Version 1.2.9 will use cubic interpolation for bump map
    if version_tuple(yp.version) < (1, 2, 9):
        height_root_ch = get_root_height_channel(yp)
        if height_root_ch:
            for layer in yp.layers:
                height_ch = get_height_channel(layer)
                if height_ch and height_ch.enable:
                    update_layer_images_interpolation(layer, 'Cubic')

    # Version 2.0 won't use custom prop for mapping and intensity
    if version_tuple(yp.version) < (2, 0, 0):

        # Previous versions have a possibility to have duplicate layer names
        layer_name_ids = {}
        for i, layer in enumerate(yp.layers):
            if layer.name in layer_name_ids:
                layer_name_ids[layer.name].append(i)
            else: layer_name_ids[layer.name] = [i]

            mask_name_ids = {}
            for j, mask in enumerate(layer.masks):
                if mask.name in mask_name_ids:
                    mask_name_ids[mask.name].append(j)
                else: mask_name_ids[mask.name] = [j]

            for mname, arr in mask_name_ids.items():
                for j in range(1, len(arr)):
                    layer.masks[arr[j]].name = get_unique_name(mname, layer.masks)

        for lname, arr in layer_name_ids.items():
            for i in range(1, len(arr)):
                yp.layers[arr[i]].name = get_unique_name(lname, yp.layers)

        # Update input outputs
        check_all_channel_ios(yp, hard_reset=True)

        height_root_ch = get_root_height_channel(yp)
        if height_root_ch and height_root_ch.enable_subdiv_setup:

            if height_root_ch.subdiv_adaptive:

                # Set max height value
                end_max_height = tree.nodes.get(height_root_ch.end_max_height)
                if end_max_height:
                    end_max_height.outputs[0].default_value /= 5.0

                # Set normal scale
                # NOTE: Smooth bump used to be enabled by default
                if height_root_ch.enable_smooth_bump or 'enable_smooth_bump' not in height_root_ch:
                    height_root_ch.enable_smooth_normal_tweak = True
                    set_entity_prop_value(height_root_ch, 'smooth_normal_tweak', 5.0)

            # Set displacement method
            if not height_root_ch.subdiv_adaptive:
                is_height_connected = False
                mats = get_all_materials_with_tree(tree)
                for mat in mats:
                    if hasattr(mat, 'displacement_method'):
                        mat.displacement_method = 'BOTH'

                    if hasattr(mat.cycles, 'displacement_method'):
                        if is_bl_newer_than(2, 80):
                            mat.cycles.displacement_method = 'BOTH'
                        else: mat.cycles.displacement_method = 'TRUE'

                    # Check if height output is connected to something
                    yp_nodes = [node for node in mat.node_tree.nodes if node.type == 'GROUP' and node.node_tree and node.node_tree.yp == yp]
                    for yp_node in yp_nodes:
                        outp = yp_node.outputs.get(height_root_ch.name + io_suffix['HEIGHT'])
                        if outp and len(outp.links) > 0:
                            is_height_connected = True

                # Update displacement connection, make sure only setup with the height socket actually connected
                if is_height_connected:
                    displacement_common.check_subdiv_setup(height_root_ch)

                updated_to_yp_200_displacement = True

        for layer in yp.layers:

            # Update height distance since the scale is divided by 5 to match closer to blender bump node value
            if height_root_ch:
                height_ch = get_height_channel(layer)
                if height_ch:
                    if not yp.use_baked and not height_root_ch.enable_subdiv_setup:
                        set_entity_prop_value(height_ch, 'bump_distance', height_ch.bump_distance * 5.0)
                        set_entity_prop_value(height_ch, 'normal_bump_distance', height_ch.normal_bump_distance * 5.0)
                        set_entity_prop_value(height_ch, 'transition_bump_distance', height_ch.transition_bump_distance * 5.0)
                    elif height_root_ch.subdiv_adaptive:
                        set_entity_prop_value(height_ch, 'bump_distance', height_ch.bump_distance / 5.0)
                        set_entity_prop_value(height_ch, 'normal_bump_distance', height_ch.normal_bump_distance / 5.0)
                        set_entity_prop_value(height_ch, 'transition_bump_distance', height_ch.transition_bump_distance / 5.0)

            # Transfer channel intensity value to layer intensity value if there's only one enabled channel
            enabled_channels = [c for c in layer.channels if c.enable]
            if len(enabled_channels) == 1:
                ch = enabled_channels[0]
                ch_idx = get_layer_channel_index(layer, ch)
                root_ch = yp.channels[ch_idx]

                set_entity_prop_value(layer, 'intensity_value', ch.intensity_value)
                set_entity_prop_value(ch, 'intensity_value', 1.0)

                if len(ch.modifiers) == 0:
                    layer.expand_channels = False

                # Transfer fcurve
                fcs = get_datablock_fcurves(tree)
                for fc in fcs:
                    m = re.match(r'yp\.layers\[(\d+)\]\.channels\[(\d+)\]\.intensity_value', fc.data_path)
                    if m:
                        mlayer = yp.layers[int(m.group(1))]
                        mch = mlayer.channels[int(m.group(2))]
                        if mch != ch: continue
                        fc.data_path = 'yp.layers[' + m.group(1) + '].intensity_value'

        # Subdiv tweak is no longer used
        height_root_ch = get_root_height_channel(yp)
        if height_root_ch and hasattr(height_root_ch, 'subdiv_tweak') and height_root_ch.subdiv_tweak != 1.0:
            height_root_ch.enable_height_tweak = True
            height_root_ch.height_tweak = height_root_ch.subdiv_tweak

        # Check for mapping actions
        fcs = get_datablock_fcurves(tree)
        new_fcs = []
        for fc in fcs:
            #print(fc.data_path)

            # New fcurve
            nfc = None

            # Get entity
            mlayer = re.match(r'yp\.layers\[(\d+)\]\.+', fc.data_path)
            mmask = re.match(r'yp\.layers\[(\d+)\]\.masks\[(\d+)\]\.+', fc.data_path)

            if mlayer: entity = yp.layers[int(mlayer.group(1))]
            if mmask: entity = yp.layers[int(mmask.group(1))].masks[int(mmask.group(2))]

            # Match data path
            m1 = re.match(r'yp\.layers\[(\d+)\]\.translation', fc.data_path)
            m2 = re.match(r'yp\.layers\[(\d+)\]\.rotation', fc.data_path)
            m3 = re.match(r'yp\.layers\[(\d+)\]\.scale', fc.data_path)
            m4 = re.match(r'yp\.layers\[(\d+)\]\.masks\[(\d+)\]\.translation', fc.data_path)
            m5 = re.match(r'yp\.layers\[(\d+)\]\.masks\[(\d+)\]\.rotation', fc.data_path)
            m6 = re.match(r'yp\.layers\[(\d+)\]\.masks\[(\d+)\]\.scale', fc.data_path)

            # Mapping
            if m1 or m2 or m3 or m4 or m5 or m6:
                mapping = get_entity_mapping(entity)
                parent_node = mapping.id_data

                # Translation
                if m1 or m4:
                    if is_bl_newer_than(2, 81):
                        new_data_path = 'nodes["' + mapping.name + '"].inputs[1].default_value'
                    else: new_data_path = 'nodes["' + mapping.name + '"].translation'

                # Rotation
                elif m2 or m5:
                    if is_bl_newer_than(2, 81):
                        new_data_path = 'nodes["' + mapping.name + '"].inputs[2].default_value'
                    else: new_data_path = 'nodes["' + mapping.name + '"].rotation'

                # Scale
                else: #elif m3 or m6:
                    if is_bl_newer_than(2, 81):
                        new_data_path = 'nodes["' + mapping.name + '"].inputs[3].default_value'
                    else: new_data_path = 'nodes["' + mapping.name + '"].scale'

                for i, kp in enumerate(fc.keyframe_points):

                    # Set current frame and value
                    #mapping.inputs[1].default_value[fc.array_index] = fc.evaluate(int(kp.co[0]))
                    bpy.context.scene.frame_set(int(kp.co[0]))
                    if m1 or m4: # Translation
                        mapping.inputs[1].default_value[fc.array_index] = entity.translation[fc.array_index]
                    elif m2 or m5: # Rotation
                        mapping.inputs[2].default_value[fc.array_index] = entity.rotation[fc.array_index]
                    elif m3 or m6: # Scale
                        mapping.inputs[3].default_value[fc.array_index] = entity.scale[fc.array_index]

                    # Insert keyframe
                    parent_node.keyframe_insert(data_path=new_data_path, frame=int(kp.co[0]))

                    # Get new fcurve
                    if not nfc:
                        nfc = [f for f in get_datablock_fcurves(parent_node) if f.data_path == new_data_path and f.array_index == fc.array_index][0]

                    # Get new keyframe point
                    nkp = nfc.keyframe_points[i]

                    # Copy keyframe props
                    copy_id_props(kp, nkp)

            new_fcs.append(nfc)

        for i, fc in reversed(list(enumerate(fcs))):

            # Get new fcurve
            nfc = new_fcs[i]
            if not nfc: continue

            # Copy modifiers
            for mod in fc.modifiers:
                nmod = nfc.modifiers.new(type=mod.type)
                copy_id_props(mod, nmod)

            # Copy fcurve props
            #copy_id_props(fc, nfc)
            nfc.mute = fc.mute
            nfc.hide = fc.hide
            nfc.extrapolation = fc.extrapolation
            nfc.lock = fc.lock

            # Remove original fcurve
            fcs.remove(fc)

    # Version 2.1 has new flag for bake info
    if version_tuple(yp.version) < (2, 1, 0):

        for root_ch in yp.channels:
            baked = tree.nodes.get(root_ch.baked)
            if baked and baked.image:
                bi = baked.image.y_bake_info
                bi.is_baked_channel = True

            # NOTE: `NORMAL` type is replaced with `VECTOR`
            if root_ch.type == 'VECTOR':
                baked_disp = tree.nodes.get(root_ch.baked_disp)
                if baked_disp and baked_disp.image:
                    bi = baked_disp.image.y_bake_info
                    bi.is_baked_channel = True

                baked_normal_overlay = tree.nodes.get(root_ch.baked_normal_overlay)
                if baked_normal_overlay and baked_normal_overlay.image:
                    bi = baked_normal_overlay.image.y_bake_info
                    bi.is_baked_channel = True

                baked_vdisp = tree.nodes.get(root_ch.baked_vdisp)
                if baked_vdisp and baked_vdisp.image:
                    bi = baked_vdisp.image.y_bake_info
                    bi.is_baked_channel = True

    # Version 2.1.3 has resolution toggle, so update the bake info
    if version_tuple(yp.version) < (2, 1, 3):

        images = get_yp_images(yp, get_baked_channels=True)
        for image in images:
            if image.y_bake_info.is_baked:
                if image.size[0] == image.size[1] == 512:
                    image.y_bake_info.image_resolution = '512'
                elif image.size[0] == image.size[1] == 1024:
                    image.y_bake_info.image_resolution = '1024'
                elif image.size[0] == image.size[1] == 2048:
                    image.y_bake_info.image_resolution = '2048'
                elif image.size[0] == image.size[1] == 4096:
                    image.y_bake_info.image_resolution = '4096'
                else: image.y_bake_info.use_custom_resolution = True

    # Version 2.1.5 has separated normal map process node
    if version_tuple(yp.version) < (2, 1, 5):

        height_root_ch = get_root_height_channel(yp)
        if height_root_ch:
            for layer in yp.layers:
                height_ch = get_height_channel(layer)
                layer_tree = get_tree(layer)
                # NOTE: This function is no longer exists
                #need_reconnect = check_channel_normal_map_nodes(layer_tree, layer, height_root_ch, height_ch)
                need_reconnect = False

                if need_reconnect:
                    reconnect_layer_nodes(layer)
                    rearrange_layer_nodes(layer)

    # Version 2.2 has list items for displaying layers
    if version_tuple(yp.version) < (2, 2, 0):
        check_list_items_then_refresh(yp)

        # Also when preview mode is on, remember current scene if it uses compositing or not
        if yp.preview_mode or yp.layer_preview_mode:
            scene = bpy.context.scene
            if is_bl_newer_than(5):
                if scene.compositing_node_group:
                    scene.yp.ori_compositing_node_name = scene.compositing_node_group.name
            else:
                if scene.yp.ori_use_compositing != scene.use_nodes:
                    scene.yp.ori_use_compositing = scene.use_nodes

        # Collapse layer channel UI when there's no modifiers
        for layer in yp.layers:
            for ch in layer.channels:
                if len(ch.modifiers) == 0 and not ch.enable_transition_bump and not ch.enable_transition_ramp and not ch.enable_transition_ao:
                    ch.expand_content = False

    # Version 2.2.1 has flag prop for baked entity
    if version_tuple(yp.version) < (2, 2, 1):
        update_bake_info_baked_entity_props(yp)

        for ch in yp.channels:

            # Use baked vcol is now has it's own property
            if ch.enable_bake_to_vcol:
                ch.use_baked_vcol = True

            # Now baked channel data can be expanded
            baked = tree.nodes.get(ch.baked)
            if baked: ch.expand_baked_data = True

    # Version 2.2.2 has more flag props for baked entity
    if version_tuple(yp.version) < (2, 2, 2):
        update_bake_info_baked_entity_props(yp)

    # Version 2.2.3 use premultiplied alpha for float image atlas and new linear gamma system
    if version_tuple(yp.version) < (2, 2, 3):

        if is_bl_newer_than(2, 80):
            # Update float image atlas to use premultiplied alpha
            for image in bpy.data.images:
                if not image.is_float: continue
                if image.yia.is_image_atlas or image.yua.is_udim_atlas:
                    if not image.is_dirty and image.alpha_mode != 'PREMUL':
                        image.alpha_mode = 'PREMUL'
                        print("INFO: Image atlas named '"+image.name+"' is now using premultiplied alpha!")

        if yp.use_linear_blending:
            # Non color layer used to be have linear node mistakenly added
            for layer in yp.layers:
                if layer.type == 'IMAGE':
                    source = get_layer_source(layer)
                    if source and source.image:
                        image = source.image
                        if not is_image_source_srgb(image, source):

                            # Check if layer is used as normal map
                            used_as_normal_map = False
                            for i, ch in enumerate(layer.channels):
                                if not ch.enable: continue
                                root_ch = yp.channels[i]
                                # NOTE: `NORMAL` type is replaced with `VECTOR`
                                if root_ch.type == 'VECTOR' and ((ch.normal_map_type in {'NORMAL_MAP', 'BUMP_NORMAL_MAP'} and not ch.override_1) or ch.normal_map_type == 'VECTOR_DISPLACEMENT_MAP'):
                                    used_as_normal_map = True
                                    break

                            # Do not add gamma modifier if layer is used as normal map
                            if not used_as_normal_map:

                                # In some cases (like in linked blend file context), adding new data is causing an error
                                try: mod = modifier_common.add_new_modifier(layer, 'MATH')
                                except Exception as e: 
                                    mod = None
                                    print('EXCEPTIION:', e)

                                if mod:
                                    mod.math_meth = 'POWER'
                                    mod_tree = get_mod_tree(mod)
                                    math = mod_tree.nodes.get(mod.math)
                                    gamma = 2.2
                                    if math:
                                        math.inputs[2].default_value = gamma
                                        math.inputs[3].default_value = gamma
                                        math.inputs[4].default_value = gamma
                                    else:
                                        mod.math_r_val = gamma
                                        mod.math_g_val = gamma
                                        mod.math_b_val = gamma

                                    # Move modifier to the first index
                                    if len(layer.modifiers) > 1:
                                        for i in reversed(range(len(layer.modifiers))):
                                            if i == 0: break
                                            index = i
                                            new_index = i-1
                                            layer.modifiers.move(index, new_index)
                                            swap_modifier_fcurves(layer, index, new_index)

                                    print('INFO: Gamma modifier added to \''+image.name+'\' layer')

        # Update linear nodes since it gets refactored
        check_yp_linear_nodes(yp, reconnect=True)

    # Version 2.3.2 has bake cage option
    if version_tuple(yp.version) < (2, 3, 2):

        # Mark use cage object for older bake info
        update_bake_info_use_cages(yp)

    # Version 2.3.3 has scale correction on normal from unwritten height bump map
    if version_tuple(yp.version) < (2, 3, 3):
        height_root_ch = get_root_height_channel(yp)
        if height_root_ch and not height_root_ch.enable_smooth_bump:
            for layer in yp.layers:
                height_ch = get_height_channel(layer)
                if height_ch:
                    if height_ch.normal_map_type in {'BUMP_MAP', 'BUMP_NORMAL_MAP'} and not height_ch.write_height:
                        height = get_entity_prop_value(height_ch, 'bump_distance')
                        set_entity_prop_value(height_ch, 'bump_distance', height * 5)

    # Version 2.3.5 has blur bake type, and no longer use get/set prop for Blender 5.0 compatibility
    if version_tuple(yp.version) < (2, 3, 5):
        images = get_yp_images(yp)

        for i, image in enumerate(images):
            bi = image.y_bake_info

            if bi.is_baked_entity:
                if bi.blur:
                    bi.blur_type = 'NOISE'

        # Update original name for channel
        for ch in yp.channels:
            ch.original_name = ch.name

            if ch.bake_to_vcol_name == '':
                ch.bake_to_vcol_name = 'Baked ' + ch.name

        height_root_ch = get_root_height_channel(yp)
        if height_root_ch:
            for layer in yp.layers:
                height_ch = get_height_channel(layer)
                if height_ch:

                    # Update to proper 'Add' max height calculation node
                    if height_ch.normal_blend_type == 'OVERLAY' and height_ch.normal_map_type in {'BUMP_MAP', 'BUMP_NORMAL_MAP'}:
                        check_all_layer_channel_io_and_nodes(layer, specific_ch=height_ch)
                        reconnect_layer_nodes(layer)
                        rearrange_layer_nodes(layer)

                    # Transition bump distance now can do negative value, so reset the value by reenabling and enabling back
                    if height_ch.enable_transition_bump:
                        height_ch.enable_transition_bump = False
                        height_ch.enable_transition_bump = True

    # Version 2.4.0 has new alpha channel system and input systems
    if version_tuple(yp.version) < (2, 4, 0):

        # Get color channel pair for alpha channel
        color_ch_name = ''
        backface_mode = ''
        alpha_socs = {}
        alpha_soc_defaults = {}
        background_values = {}
        mats = get_materials_using_yp(yp)
        for mat in mats:
            alpha_socs[mat.name] = {}
            alpha_soc_defaults[mat.name] = {}
            yp_nodes = [node for node in mat.node_tree.nodes if node.type == 'GROUP' and node.node_tree and node.node_tree.yp == yp]
            for node in yp_nodes:
                alpha_socs[mat.name][node.name] = []
                for ch in yp.channels:

                    if ch.enable_alpha:

                        # Remember original connections
                        inp = node.inputs.get(ch.name + io_suffix['ALPHA'])
                        outp = node.outputs.get(ch.name + io_suffix['ALPHA'])

                        if inp: 
                            alpha_soc_defaults[mat.name][node.name] = background_values['Alpha'] = inp.default_value
                        if outp:
                            for link in outp.links:
                                alpha_socs[mat.name][node.name].append(link.to_socket)

                        ch.enable_alpha = False
                        color_ch_name = ch.name
                        backface_mode = ch.backface_mode

                    # NOTE: `NORMAL` type is replaced with `VECTOR`
                    if ch.type != 'VECTOR':
                        inp = node.inputs.get(ch.name)
                        if inp:
                            val = inp.default_value
                            if ch.type == 'RGB':
                                val = Color((val[0], val[1], val[2]))
                            background_values[ch.name] = val

        if color_ch_name != '':

            # Create alpha channel
            alpha_ch = channel_common.create_new_yp_channel(tree, 'Alpha', 'VALUE', non_color=True, add_bake_target=False)
            alpha_ch.special_type = 'ALPHA'
            if backface_mode != '':
                alpha_ch.backface_mode = backface_mode
            yp.halt_update = True
            alpha_ch.alpha_pair_name = color_ch_name
            yp.halt_update = False

            # Move index
            color_ch = yp.channels.get(color_ch_name)
            color_idx = get_channel_index(color_ch)
            channel_common.set_channel_index(alpha_ch, color_idx+1)

            # Repoint after creating new data
            color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)

            check_all_channel_ios(yp, yp_node=None)

            mats = get_materials_using_yp(yp)
            for mat in mats:
                for node in mat.node_tree.nodes:
                    if node.type == 'GROUP' and node.node_tree and node.node_tree.yp == yp:
                        if mat.name in alpha_socs and node.name in alpha_socs[mat.name]:
                            socs = alpha_socs[mat.name][node.name]
                            outp = node.outputs.get(alpha_ch.name)
                            # Connect to original sockets
                            for soc in socs:
                                mat.node_tree.links.new(outp, soc)

                        if mat.name in alpha_soc_defaults and node.name in alpha_soc_defaults[mat.name]:
                            inp = node.inputs.get(alpha_ch.name)
                            inp.default_value = alpha_soc_defaults[mat.name][node.name]

        # Convert background layer to solid color
        for layer in yp.layers:
            if layer.type == 'BACKGROUND':
                layer_common.replace_layer_type(layer, 'COLOR')
                if 'Solid Color' in layer.name: layer.name = 'Hole'

                source = get_layer_source(layer)
                alpha_base = 1.0
                if 'Alpha' in background_values:
                    alpha_base = background_values['Alpha']
                source.outputs[0].default_value = (alpha_base, alpha_base, alpha_base, 1.0)

                layer_color_ch, layer_alpha_ch = get_layer_color_alpha_ch_pairs(layer)

                # Enable the alpha channel
                if layer_alpha_ch: layer_alpha_ch.enable = True

                if alpha_base != 0.0:
                    # Dealing with non-zero alpha base
                    for i, ch in enumerate(layer.channels):
                        if ch == layer_alpha_ch: continue
                        root_ch = yp.channels[i]
                        if root_ch.name in background_values:
                            val = background_values[root_ch.name]
                            ch.override = True
                            if ch == layer_color_ch:
                                ch.unpair_alpha = True

                            if root_ch.type == 'RGB':
                                set_entity_prop_value(ch, 'override_color', val)
                            else: set_entity_prop_value(ch, 'override_value', val)
                else:
                    # Disable the color channel if the alpha value is 0.0
                    layer_color_ch.enable = False

                # Dealing with transition ramp
                if layer_color_ch and layer_color_ch.enable_transition_ramp:
                    layer_color_ch.enable = True
                    layer_color_ch.unpair_alpha = True
                    height_ch = get_height_channel(layer)
                    if height_ch and height_ch.enable_transition_bump and not height_ch.transition_bump_flip:
                        set_entity_prop_value(layer_alpha_ch, 'transition_bump_fac', 0.0)

        # Version 2.4.0 has refactored layer channel input
        for layer in yp.layers:

            # Layer channels
            for i, ch in enumerate(layer.channels):
                root_ch = yp.channels[i]
                if ch.layer_input == 'RGB':
                    if layer.type == 'GABOR':
                        ch.socket_input_name = 'Value'
                    else: ch.socket_input_name = 'Color'
                elif ch.layer_input == 'ALPHA':
                    if is_bl_newer_than(2, 81) and layer.type == 'VORONOI':
                        ch.socket_input_name = 'Distance'
                    elif layer.type == 'GABOR':
                        ch.socket_input_name = 'Phase'
                    elif layer.type in {'IMAGE', 'VCOL'}:
                        ch.socket_input_name = 'Alpha'
                    else: ch.socket_input_name = 'Factor'

                # Apparently normal channel use the same input as the bump map in previous versions
                # NOTE: `NORMAL` type is replaced with `VECTOR`
                if root_ch.type == 'VECTOR':
                    ch.socket_input_1_name = ch.socket_input_name

            # Masks
            for mask in layer.masks:
                if mask.source_input in {'RGB', 'R', 'G', 'B'}:
                    if mask.type == 'GABOR':
                        mask.socket_input_name = 'Value'
                    else: mask.socket_input_name = 'Color'

                    if mask.source_input in {'R', 'G', 'B'}:
                        mask.swizzle_input_mode = mask.source_input

                elif mask.source_input == 'ALPHA':
                    if is_bl_newer_than(2, 81) and mask.type == 'VORONOI':
                        mask.socket_input_name = 'Distance'
                    elif mask.type == 'GABOR':
                        mask.socket_input_name = 'Phase'
                    elif mask.type in {'IMAGE', 'VCOL'}:
                        mask.socket_input_name = 'Alpha'
                    else: mask.socket_input_name = 'Factor'

        # There can be the remains of mistakenly baked fake lighting layers/masks in previous versions
        for layer in yp.layers:
            ltree = get_tree(layer)
            for n in ltree.nodes:
                if n.type == 'TEX_IMAGE' and n.image and len(n.outputs[0].links) == 0 and 'Fake Lighting' in n.image.name and ' Temp' in n.image.name:
                    print('INFO: Unused image named \''+n.image.name+'\' is removed!')
                    simple_remove_node(ltree, n)

        # HACK: Enable and reenable layer to make sure internal nodes connected correctly
        for layer in yp.layers:
            if layer.enable:
                layer.enable = False
                layer.enable = True

    # Version 2.4.1 has fix for inbetween invert modifier mask
    if version_tuple(yp.version) < (2, 4, 1):

        # Vector sockect can be mistakenly connected to invert mask source input
        for layer in yp.layers:
            for mask in layer.masks:
                if mask.type == 'MODIFIER' and mask.modifier_type == 'INVERT':
                    mask_tree = get_mask_tree(mask)
                    mask_source = mask_tree.nodes.get(mask.source)
                    if mask_source and len(mask_source.inputs[0].links) > 0:
                        mask_tree.links.remove(mask_source.inputs[0].links[0])

    # Version 3.0.0 has separated normal, height, and vector displacement channel
    if version_tuple(yp.version) < (3, 0, 0):

        normal_ch = None
        normal_ch_idx = -1
        displacement_setup_needed = False 
        alpha_ch = None

        # Check if there's legacy special channels
        for i, ch in enumerate(yp.channels):

            # Convert normal channel
            # NOTE: `NORMAL` type is replaced with `VECTOR`
            if ch.type == 'VECTOR':
                normal_ch = ch
                normal_ch_idx = i
                displacement_setup_needed = ch.enable_subdiv_setup

                # Replace normal channel to vector type with normal special type
                ch.type = 'VECTOR'
                ch.special_type = 'NORMAL'

            # Convert alpha channel
            if ch.is_alpha:
                yp.halt_update = True
                ch.special_type = 'ALPHA'
                alpha_ch = ch
                yp.halt_update = False

        # Create new bake targets matching the available channels
        for ch in yp.channels:
            if ch == alpha_ch and alpha_ch.alpha_combine_to_baked_color: continue

            baked = tree.nodes.get(ch.baked)
            bt = create_bake_target_from_channel(ch)
            if baked:
                ch.bake_target_name = bt.name

            # Outside nodes
            bt.baked_node_outside = ch.baked_outside
            ch.baked_normal_outside = ch.baked_outside_normal_process

            # Vertex color bake target
            vbt = None
            if ch.enable_bake_to_vcol:
                vbt = create_bake_target_from_channel(ch, use_vcol=True)
                if ch.use_baked_vcol:
                    ch.bake_target_name = vbt.name
                vbt.baked_node_outside = ch.baked_outside_vcol

            # Alpha bake target
            if alpha_ch and alpha_ch.alpha_pair_name == ch.name and alpha_ch.alpha_combine_to_baked_color:
                bt.a.channel_name = alpha_ch.name
                if vbt: vbt.a.channel_name = alpha_ch.name

        if normal_ch != None:

            # Check if any layers are using bump/vdm
            bump_found = False
            vdm_found = False
            for layer in yp.layers:
                try: nch = layer.channels[normal_ch_idx]
                except Exception as e: nch = None

                if nch:
                    if nch.normal_map_type in {'BUMP_MAP', 'BUMP_NORMAL_MAP'}:
                        bump_found = True
                    elif nch.normal_map_type == 'VECTOR_DISPLACEMENT_MAP':
                        vdm_found = True

            yp.halt_update = True

            if bump_found or vdm_found:
                # Delete some nodes since it's no longer needed
                remove_node(tree, normal_ch, 'end_linear')
                remove_node(tree, normal_ch, 'end_normal_engine_filter')

            height_ch_idx = -1
            if bump_found:

                height_ch_name = get_unique_name('Height', yp.channels)

                # Create height channel
                height_ch = channel_common.create_new_yp_channel(tree, height_ch_name, 'VALUE', non_color=True, special_type='HEIGHT', add_bake_target=False)
                height_ch.use_height_as_bump = not displacement_setup_needed
                #height_ch.enable_smooth_bump = False

                # Move index
                channel_common.set_channel_index(height_ch, normal_ch_idx, move_fcurves=False)

                # Get correct indices for normal and height channel
                height_ch_idx = normal_ch_idx
                normal_ch_idx = height_ch_idx + 1

                # Get the channels again since it got new index
                height_ch = yp.channels[height_ch_idx]
                normal_ch = yp.channels[normal_ch_idx]

                # Create height bake target
                height_baked_node = tree.nodes.get(normal_ch.baked_disp)
                height_bt = create_bake_target_from_channel(height_ch, baked_node=height_baked_node)
                height_bt.baked_node_outside = normal_ch.baked_outside_disp
                if height_baked_node:
                    height_bt.max_value_node = normal_ch.end_max_height
                    height_ch.bake_target_name = height_bt.name

                # The default height channel will normalize the bake
                height_bt.height_normalize = True

                # Create normal without height bake target
                norm_woh_baked_node = tree.nodes.get(normal_ch.baked_normal_overlay)
                norm_woh_bt_name = tree.name+' '+normal_ch.name+' without Height'
                norm_woh_bt = create_bake_target_from_channel(normal_ch, baked_node=norm_woh_baked_node, bt_name=norm_woh_bt_name)
                norm_woh_bt.normal_includes_height = False
                norm_woh_bt.baked_node_outside = normal_ch.baked_outside_normal_overlay

                # Repoint some nodes
                if height_ch.baked != '':
                    height_ch.no_layer_using = False
                    # NOTE: Normalize height is enabled if height is baked before version 3.0
                    #height_ch.use_height_normalize = True

                # Update bake target
                for bt in yp.bake_targets:
                    if bt in {height_bt, norm_woh_bt}: continue
                    for letter in rgba_letters:
                        btc = getattr(bt, letter)
                        if btc.channel_name == normal_ch.name and btc.normal_type == 'DISPLACEMENT':
                            btc.channel_name = height_ch_name

            vdm_ch_idx = -1
            if vdm_found:

                vdm_ch_name = get_unique_name('Vector Displacement', yp.channels)

                # Create vdm channel
                vdm_ch = channel_common.create_new_yp_channel(tree, vdm_ch_name, 'RGB', non_color=True, special_type='VDISP', add_bake_target=False)

                # Swap index
                vdm_ch_idx = get_channel_index(vdm_ch)
                if vdm_ch_idx != normal_ch_idx+1:
                    channel_common.set_channel_index(vdm_ch, normal_ch_idx+1)
                    vdm_ch_idx = normal_ch_idx + 1

                # Create vdm bake target
                baked_node = tree.nodes.get(normal_ch.baked_vdisp)
                vdm_bt = create_bake_target_from_channel(vdm_ch, baked_node=baked_node)
                vdm_bt.baked_node_outside = normal_ch.baked_outside_vdisp
                if baked_node:
                    vdm_ch.bake_target_name = vdm_bt.name

                # Repoint some nodes
                if vdm_ch.baked != '':
                    vdm_ch.no_layer_using = False

                # Update bake target
                for bt in yp.bake_targets:
                    if bt == vdm_bt: continue
                    for letter in rgba_letters:
                        btc = getattr(bt, letter)
                        if btc.channel_name == normal_ch.name and btc.normal_type == 'VECTOR_DISPLACEMENT':
                            btc.channel_name = vdm_ch_name

            for layer in yp.layers:
                ltree = get_tree(layer)

                # Get related channels
                nch = layer.channels[normal_ch_idx]
                hch = layer.channels[height_ch_idx] if bump_found else None
                vch = layer.channels[vdm_ch_idx] if vdm_found else None

                copy_exception_props = ['name']

                if nch.normal_map_type != 'NORMAL_MAP':
                    # Delete all nodes referenced, it will be fine since all will be rebuilt
                    for prop in nch.bl_rna.properties:
                        if prop.type == 'STRING' and (
                            prop.identifier not in {'name', 'source', 'source_1'} 
                            and not prop.identifier.startswith('cache_')
                            and not prop.identifier.endswith('_name')
                            ):
                            remove_node(ltree, nch, prop.identifier)
                            copy_exception_props.append(prop.identifier)

                # Copy props
                if hch and nch.normal_map_type in {'BUMP_MAP', 'BUMP_NORMAL_MAP'}:
                    copy_id_props(nch, hch, copy_exception_props)

                    # Convert some props
                    hch.use_height_as_normal = not hch.write_height
                    if 'normal_blend_type' in nch:
                        if nch['normal_blend_type'] == 0:
                            hch.height_blend_type = 'MIX'
                        elif nch['normal_blend_type'] == 1:
                            hch.height_blend_type = 'ADD'
                        elif nch['normal_blend_type'] == 2:
                            hch.height_blend_type = 'COMPARE'
                            nch['normal_blend_type'] = 0
                    
                    # Clear modifiers for normal channel
                    nch.modifiers.clear()

                if vch and nch.normal_map_type == 'VECTOR_DISPLACEMENT_MAP':
                    copy_id_props(nch, vch, copy_exception_props)

                    if nch.normal_blend_type == 'OVERLAY':
                        vch.blend_type = 'ADD'
                    else: vch.blend_type = 'MIX'

                # Repoint normal props
                nch.source = nch.source_1
                nch.source_1 = ''
                nch.override_type = nch.override_1_type
                nch.override = nch.override_1

                # Move normal modifiers
                # TODO: Remove modifiers_1 prop entirely
                for m in nch.modifiers_1:
                    new_m = nch.modifiers.add()
                    copy_id_props(m, new_m)
                nch.modifiers_1.clear()

                # Move keyframes/drivers
                # TODO: Bump + Normal Map type is not considered yet
                if hch:
                    if nch.normal_map_type == 'NORMAL_MAP':
                        swap_layer_channel_fcurves(layer, height_ch_idx, normal_ch_idx)
                    elif vch and nch.normal_map_type == 'VECTOR_DISPLACEMENT_MAP':
                        swap_layer_channel_fcurves(layer, height_ch_idx, vdm_ch_idx)
                elif vch and nch.normal_map_type == 'VECTOR_DISPLACEMENT_MAP':
                    swap_layer_channel_fcurves(layer, normal_ch_idx, vdm_ch_idx)

                # Automatically enable new layer channel for group and background layers
                if layer.type in {'GROUP', 'BACKGROUND'}:
                    if hch: hch.enable = True
                    if vch: vch.enable = True

                # Disable normal channel if it's a bump channel
                elif nch.normal_map_type in {'BUMP_MAP', 'VECTOR_DISPLACEMENT_MAP'}:
                    nch.enable = False

            yp.halt_update = False

            # Update input outputs
            check_all_channel_ios(yp, yp_node=None)

            # Displacement setup
            if displacement_setup_needed:

                # Get material using yp
                mats = get_materials_using_yp(yp)
                for mat in mats:
                    for node in mat.node_tree.nodes:
                        if node.type == 'GROUP' and node.node_tree and node.node_tree.yp == yp:

                            if bump_found:
                                # Getting the channel again just in case
                                height_ch = [c for c in yp.channels if c.special_type == 'HEIGHT'][0]

                                # Do setup
                                disp = channel_common.do_displacement_node_setup(mat, node, height_ch)

                                # Update displacement node to use 1.0  scale and 0.0 midlevel
                                if disp:
                                    scale_inp = disp.inputs.get('Scale')
                                    midlevel_inp = disp.inputs.get('Midlevel')

                                    if scale_inp: #and scale_inp.default_value == 0.0:
                                        scale_inp.default_value = 1.0

                                    if midlevel_inp: #and midlevel_inp.default_value == 0.5:
                                        midlevel_inp.default_value = 0.0

                            if vdm_found:
                                # Getting the channel again just in case
                                vdm_ch = [c for c in yp.channels if c.special_type == 'VDISP'][0]

                                # Do setup
                                channel_common.do_displacement_node_setup(mat, node, vdm_ch, is_vector_disp=True)

                            # Hide base value since some older versions doesn't do that
                            norm_chs = [c for c in yp.channels if c.special_type == 'NORMAL']
                            if norm_chs:
                                norm_ch = norm_chs[0]
                                inp = get_tree_input_by_name(node.node_tree, norm_ch.name)
                                if inp and hasattr(inp, 'hide_value'):
                                    inp.hide_value = True
                                else:
                                    inp = node.inputs.get(norm_ch.name)
                                    if inp and hasattr(inp, 'hide_value'):
                                        inp.hide_value = True

        # Convert some outside nodes
        mats = get_materials_using_yp(yp)
        for mat in mats:

            # Frame nodes
            frame = mat.node_tree.nodes.get(yp.baked_outside_frame)
            if frame:
                bt_frame = Bake.get_bake_target_outside_frame(yp, mat)
                switch_frame(frame, bt_frame, mat.node_tree)

            # UV nodes
            uv = mat.node_tree.nodes.get(yp.baked_outside_uv)
            if uv: uv.name = Bake.UV_OUTSIDE_PREFIX + uv.uv_map
            yp.baked_outside_uv = ''

            # Channel related nodes
            for ch in yp.channels:

                # Remove outsde displacement nodes
                baked_disp_proc = mat.node_tree.nodes.get(ch.baked_outside_disp_process)
                baked_vdisp_proc = mat.node_tree.nodes.get(ch.baked_outside_vdisp_process)

                disp_nodes = [baked_disp_proc, baked_vdisp_proc]

                for n in disp_nodes:
                    if n != None:
                        do_remove = True
                        for outp in n.outputs:
                            if len(outp.links) > 0:
                                do_remove = False
                                break
                        if do_remove:
                            mat.node_tree.nodes.remove(n)

        # Convert root channel modifiers to 'PREV_LAYERS' layer
        any_root_ch_modifiers = False
        for i, root_ch in enumerate(yp.channels):
            if any(root_ch.modifiers):
                any_root_ch_modifiers = True

                yp.halt_update = True

                # Create new layer
                layer = layer_common.add_new_layer(
                    tree, root_ch.name+' Adjustment', 'PREV_LAYERS', i,
                    'MIX', 'MIX', 'BUMP_MAP',
                    'UV')

                # Copy modifiers
                for mod in root_ch.modifiers:
                    new_mod = layer.modifiers.add()
                    copy_id_props(mod, new_mod)
                    modifier_common.check_modifier_nodes(new_mod, get_tree(layer), tree)

                # Uncollapse the UI
                layer.expand_content = True

                yp.halt_update = False

                # Remove root channel modifiers
                root_ch.modifiers.clear()

        if any_root_ch_modifiers:
            check_all_channel_ios(yp)

        # Preview mode now has it's own channel index
        yp.preview_mode_channel_index = yp.active_channel_index

        # Preview mode is now unified
        if yp.layer_preview_mode:
            yp.preview_mode = True
            yp.preview_mode_type = yp.layer_preview_mode_type

        # Copy the first bake target to the global settings
        first_bt = None
        for bt in yp.bake_targets:
            if bt.data_type == 'IMAGE':
                first_bt = bt
                break

        if first_bt:
            gloset = yp.bake_target_global_settings

            props = BakeTarget.get_global_settings_props()
            for prop in props:
                if hasattr(first_bt, prop):
                    # Avoid checking UDIM when setting uv map
                    ori_halt_update = yp.halt_update
                    if prop == 'uv_map':
                        yp.halt_update = True

                    setattr(gloset, prop, getattr(first_bt, prop))

                    if prop == 'uv_map':
                        yp.halt_update = ori_halt_update

            # Also copy from image's bake info for some other props
            baked_node = tree.nodes.get(first_bt.baked_node)
            if baked_node and baked_node.image:
                bi = baked_node.image.y_bake_info
                gloset.use_float_for_displacement = bi.use_float_for_displacement
                gloset.use_float_for_normal = bi.use_float_for_normal
                if bi.use_osl: gloset.bake_device = 'OSL'

        # Update list item since there's a new base layer
        ListItem.refresh_list_items(yp)

    # Version 3.0 has wrong colorspace for some baked bake target image
    if version_tuple(yp.version) < (3, 0, 1):
        color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)
        for bt in yp.bake_targets:
            if bt.data_type != 'IMAGE': continue
            baked_node = tree.nodes.get(bt.baked_node)
            if baked_node and baked_node.image:
                chs = get_bake_target_channels(bt)
                any_linear_ch = any([c for c in chs if c.colorspace == 'LINEAR' or c.special_type == 'NORMAL'])
                use_noncolor = any_linear_ch and not (len(chs) == 2 and color_ch and color_ch.colorspace == 'SRGB' and color_ch in chs and alpha_ch in chs)

                img = baked_node.image
                if img.is_float:
                    img.colorspace_settings.name = get_linear_color_name()
                elif use_noncolor:
                    img.colorspace_settings.name = get_noncolor_name()
                else: img.colorspace_settings.name = get_srgb_name()

    # Version 3.0.2 added normal convention, converted from image_flip_y
    if version_tuple(yp.version) < (3, 0, 2):
        for layer in yp.layers:
            for i, ch in enumerate(layer.channels):
                try: root_ch = yp.channels[i]
                except: continue
                if root_ch.special_type == 'NORMAL' and (layer.image_flip_y or ch.image_flip_y):
                    # Remove flip_y node from layer
                    layer_tree = get_tree(layer)
                    flip_y = layer_tree.nodes.get(layer.flip_y)
                    if flip_y: remove_node(layer_tree, layer, 'flip_y')

                    ch.normal_convention = 'DIRECTX'

    # Version 3.1 has layer original names
    if version_tuple(yp.version) < (3, 1, 0):
        for layer in yp.layers:
            layer.original_name = layer.name
            for mask in layer.masks:
                mask.original_name = mask.name

    # SECTION II: Updates based on the blender version

    # Blender 2.92 can finally access it's vertex color alpha
    if is_bl_newer_than(2, 92) and (is_created_before(2, 92, 0) or version_tuple(yp.blender_version) < (2, 92, 0)):
        show_message = False
        for layer in yp.layers:
            # Update vcol layer to use alpha by reconnection
            if layer.type == 'VCOL':
                reconnect_layer_nodes(layer)
                rearrange_layer_nodes(layer)
                show_message = True

        if show_message:
            print("INFO: Now " + get_addon_title() + " is capable to use vertex paint alpha since Blender 2.92, Enjoy!")

    # Blender 4.1 no longer has musgrave node
    if is_bl_newer_than(4, 1) and (is_created_before(4, 1) or version_tuple(yp.blender_version) < (4, 1, 0)):
        show_message = False
            
        for layer in yp.layers:
            if layer.type == 'MUSGRAVE':
                layer.type = 'NOISE'
                show_message = True
            for ch in layer.channels:
                if ch.override_type == 'MUSGRAVE':
                    ch.override_type = 'NOISE'
                if ch.override_1_type == 'MUSGRAVE':
                    ch.override_1_type = 'NOISE'
            for mask in layer.masks:
                if mask.type == 'MUSGRAVE':
                    mask.type = 'NOISE'
                    show_message = True

        if show_message:
            print("INFO: 'Musgrave' node is no longer available since Blender 4.1, converting it to 'Noise'..")

    # SECTION III: Updates based on the blender version and yp version

    # Version 1.1.0 or Blender 2.90 hide default normal input
    if version_tuple(yp.version) < (1, 1, 0) or (is_created_before(2, 90) and is_bl_newer_than(2, 90)) or (version_tuple(yp.version) < (3, 0, 0) and not is_bl_newer_than(2, 90)):

        normal_root_ch = get_root_normal_channel(yp)
        if normal_root_ch:
            inp = get_tree_input_by_name(tree, normal_root_ch.name)
            if inp and hasattr(inp, 'hide_value'): 
                inp.hide_value = True
                print("INFO: " + tree.name + " Normal input is hidden since Blender 2.90!")
            else:
                mats = get_materials_using_yp(yp)
                for mat in mats:
                    for node in mat.node_tree.nodes:
                        if node.type == 'GROUP' and node.node_tree and node.node_tree.yp == yp:
                            inp = node.inputs.get(normal_root_ch.name)
                            if inp and hasattr(inp, 'hide_value'):
                                inp.hide_value = True

    # Blender 3.4 and version 1.0.9 will make sure all mix node using the newest type
    if version_tuple(yp.version) < (1, 0, 9) and is_bl_newer_than(3, 4):
        print('INFO:', 'Converting old mix rgb nodes to newer ones...')
        convert_mix_nodes(tree)

    # Version 1.0.12 will use newer tangent process nodes in Blender 3.0 or above
    if is_bl_newer_than(3) and (
            version_tuple(yp.version) < (1, 0, 12) or is_created_before(3) or version_tuple(yp.blender_version) < (3, 0, 0)
        ):
        update_tangent_process(tree, TANGENT_PROCESS_300)
        updated_to_tangent_process_300 = True

    # Update tangent process from Blender 2.79 to 2.8x and 2.9x
    if not is_bl_newer_than(3) and is_bl_newer_than(2, 80) and (is_created_before(2, 80) or version_tuple(yp.blender_version) < (2, 80, 0)):
        update_tangent_process(tree, TANGENT_PROCESS)

    # Update blender version
    if version_tuple(yp.blender_version) < version_tuple(get_current_blender_version_str()):
        yp.blender_version = get_current_blender_version_str()

    # Update version
    if version_tuple(yp.version) < version_tuple(cur_version):
        yp.version = cur_version
        # Update info nodes
        create_info_nodes(tree) 
        print('INFO:', tree.name, 'is updated to version', cur_version)

    return updated_to_tangent_process_300, updated_to_yp_200_displacement

@persistent
def update_routine(name):
    T = time.time()

    # Flags
    updated_to_tangent_process_300 = False
    updated_to_yp_200_displacement = False

    # Remove smooth bump first
    remove_smooth_bump_setup(check_io=False)

    # Get all yp trees
    yp_trees = [ng for ng in bpy.data.node_groups if hasattr(ng, 'yp') and ng.yp.is_ypaint_node]

    for ng in yp_trees:   
        # Update yp tree
        flag1, flag2 = update_yp_tree(ng)
        if flag1: updated_to_tangent_process_300 = True
        if flag2: updated_to_yp_200_displacement = True

        # Fill list items if it's still empty
        check_list_items_then_refresh(ng.yp)

    # Remove tangent sign vertex colors for Blender 3.0+
    if updated_to_tangent_process_300:
        remove_tangent_sign_vcols()

    # Remove old displace modifiers from all objects
    if updated_to_yp_200_displacement:
        for obj in bpy.data.objects:
            for mod in reversed(obj.modifiers):
                if mod.type == 'DISPLACE' and mod.name.startswith('yP_Displace'):
                    set_active_object(obj)
                    bpy.ops.object.modifier_remove(modifier=mod.name)

    # Special update for opening Blender 2.7x file
    filepath = get_addon_filepath() + "lib.blend"
    if is_created_before(2, 80) and is_bl_newer_than(2, 80) and bpy.data.filepath != filepath:

        legacy_groups = []
        newer_groups = []
        newer_group_names = []

        for ng in bpy.data.node_groups:

            m = re.match(r'^(~yPL .+)(?: Legacy)(?:_Copy)?(?:\.\d{3}?)?$', ng.name)
            if m and ng.name not in legacy_groups:
                legacy_groups.append(ng)
                new_group_name = m.group(1)
                # Tangent process has its own tangent process for blender 3.0 and above
                if new_group_name == TANGENT_PROCESS and is_bl_newer_than(3):
                    newer_group_name = TANGENT_PROCESS_300
                newer_group_names.append(new_group_name)

        # Load node groups
        with bpy.data.libraries.load(filepath) as (data_from, data_to):
            from_ngs = data_from.node_groups
            to_ngs = data_to.node_groups
            for ng in from_ngs:
                if ng in newer_group_names:
                    to_ngs.append(ng)

        # Fill newer groups
        for name in newer_group_names:
            newer_groups.append(bpy.data.node_groups.get(name))

        # List of already copied groups
        copied_groups = []

        # Update from legacy to newer groups
        for i, legacy_ng in enumerate(legacy_groups):
            newer_ng = newer_groups[i]

            if '_Copy' not in legacy_ng.name:

                # Search for legacy tree usages
                for mat in bpy.data.materials:
                    if not mat.node_tree: continue
                    for node in mat.node_tree.nodes:
                        if node.type == 'GROUP' and node.node_tree == legacy_ng:
                            node.node_tree = newer_ng

                for group in bpy.data.node_groups:
                    for node in group.nodes:
                        if node.type == 'GROUP' and node.node_tree == legacy_ng:
                            node.node_tree = newer_ng

                print('INFO:', legacy_ng.name, 'is replaced by', newer_ng.name + '!')

                # Remove old tree
                remove_datablock(bpy.data.node_groups, legacy_ng)

                # Create info frames
                create_info_nodes(newer_ng)

            else:

                used_nodes = []
                parent_trees = []

                # Search for old tree usages
                for mat in bpy.data.materials:
                    if not mat.node_tree: continue
                    for node in mat.node_tree.nodes:
                        if node.type == 'GROUP' and node.node_tree == legacy_ng:
                            used_nodes.append(node)
                            parent_trees.append(mat.node_tree)

                for group in bpy.data.node_groups:
                    for node in group.nodes:
                        if node.type == 'GROUP' and node.node_tree == legacy_ng:
                            used_nodes.append(node)
                            parent_trees.append(group)

                #print(legacy_ng.name, used_nodes)

                if used_nodes:

                    # Remember original tree
                    ori_tree = used_nodes[0].node_tree

                    # Duplicate lib tree
                    if '_Copy' not in newer_ng.name:
                        newer_ng.name += '_Copy'
                    used_nodes[0].node_tree = newer_ng.copy()
                    new_tree = used_nodes[0].node_tree
                    #newer_ng.name = name

                    print('INFO:', ori_tree.name, 'is replaced by', new_tree.name + '!')

                    if newer_ng not in copied_groups:
                        copied_groups.append(newer_ng)

                    # Copy some nodes inside
                    for n in new_tree.nodes:
                        if n.name.startswith('_'):
                            # Try to get the node in original tree
                            ori_n = ori_tree.nodes.get(n.name)
                            if ori_n: copy_node_props(ori_n, n)

                    # Delete original tree
                    remove_datablock(bpy.data.node_groups, ori_tree)

                    # Create info frames
                    create_info_nodes(new_tree)

        # Remove already copied groups
        for ng in copied_groups:
            remove_datablock(bpy.data.node_groups, ng)

    # Update bake infos for Blender 2.78 or lower
    if is_created_before(2, 79) and is_bl_newer_than(2, 79):

        for image in bpy.data.images:
            bi = image.y_bake_info

            for so in bi.selected_objects:
                o = bpy.data.objects.get(so.object_name)
                if o: so.object = o

            for oo in bi.other_objects:
                o = bpy.data.objects.get(oo.object_name)
                if o: oo.object = o

            for segment in image.yia.segments:
                bi = segment.bake_info

                for so in bi.selected_objects:
                    o = bpy.data.objects.get(so.object_name)
                    if o: so.object = o

                for oo in bi.other_objects:
                    o = bpy.data.objects.get(oo.object_name)
                    if o: oo.object = o

        print('INFO: Bake Info is updated to be able to point directly to object since Blender 2.79')

    # Dealing with new Blender 3.4 mix node and baked outside
    if is_created_before(3, 4) and is_bl_newer_than(3, 4):
        any_changes = False
        mats = get_all_materials_with_yp_nodes()
        for mat in mats:
            mtree = mat.node_tree
            yp_nodes = []
            for node in mat.node_tree.nodes:
                if node.type == 'GROUP' and node.node_tree and node.node_tree.yp.is_ypaint_node and node not in yp_nodes:
                    yp_nodes.append(node)

            for node in yp_nodes:
                yp = node.node_tree.yp

                for ch in yp.channels:
                    for con in ch.ori_to:
                        node = mtree.nodes.get(con.node)
                        if node.type == 'MIX':
                            if con.socket_index == 1:
                                con.socket_index = 6
                            if con.socket_index == 2:
                                con.socket_index = 7
                            any_changes = True

        if any_changes:
            print('INFO: Outside nodes are now correctly connected with the newer Blender 3.4 mix node!')

    print('INFO: ' + get_addon_title() + ' update routine is done in', '{:0.2f}'.format((time.time() - T) * 1000), 'ms!')

def get_inside_group_update_names(tree, update_names):

    for n in tree.nodes:
        if n.type == 'GROUP' and n.node_tree and n.node_tree.name not in update_names:
            update_names.append(n.node_tree.name)
            update_names = get_inside_group_update_names(n.node_tree, update_names)

    return update_names

def fix_missing_lib_trees(tree, problematic_trees):
    for node in tree.nodes:
        if node.type != 'GROUP' or not node.node_tree: continue
        if node.node_tree.is_missing:
            fixed_trees = [ng for ng in bpy.data.node_groups if ng.name == node.node_tree.name and not ng.is_missing]
            if fixed_trees: 
                if node.node_tree not in problematic_trees:
                    problematic_trees.append(node.node_tree)
                node.node_tree = fixed_trees[0]
        else:
            problematic_trees = fix_missing_lib_trees(node.node_tree, problematic_trees)

    return problematic_trees

def copy_lib_tree_contents(tree, lib_tree, lib_trees):

    # Check for the versions first
    cur_ver = get_lib_revision(tree)
    lib_ver = get_lib_revision(lib_tree)
    if cur_ver >= lib_ver: return

    # Update other libraries inside the tree
    for n in tree.nodes:
        if n.type == 'GROUP' and n.node_tree:
            m = re.match(r'^(~yPL .+?)(?:_Copy?)?(?:\.\d{3}?)?$', n.node_tree.name)
            if not m: continue
            lname = m.group(1)
            ltree = [t for t in lib_trees if re.search(r'^' + re.escape(lname) + r'(?:\.\d{3}?)?$', t.name)]
            if not ltree: continue
            ltree = ltree[0]
            copy_lib_tree_contents(n.node_tree, ltree, lib_trees)       

    valid_nodes = []

    # Create new nodes
    for n in lib_tree.nodes:

        # Skip some nodes
        if (n.name in tree.nodes and (
            n.name.startswith('_') or #  Underscore meant the node stays the same
            (lib_tree.name == HEMI and n.name in {'Normal', 'Vector Transform'}) # Hemi node will keep these nodes
            )): 
            nn = tree.nodes.get(n.name)
            valid_nodes.append(nn)
            continue

        # Remove current node first
        if n.name in tree.nodes:
            tree.nodes.remove(tree.nodes[n.name])

        # Create new node
        new_n = tree.nodes.new(n.bl_idname)
        new_n.name = n.name
        valid_nodes.append(new_n)

        # Checking if sub lib tree already exists
        if n.type == 'GROUP':
            # NOTE: Finding '_Copy' in name is still doing nothing here
            m = re.match(r'^(~yPL .+?)(?:_Copy?)?(?:\.\d{3}?)?$', n.node_tree.name)
            if m:
                lib_name = m.group(1)
                sublib = bpy.data.node_groups.get(lib_name)
                if sublib:
                    new_n.node_tree = sublib

            # Fallback if node tree is not found
            if new_n.node_tree == None:
                new_n.node_tree = n.node_tree

        if n.type not in {'REROUTE'}:
            copy_node_props(n, new_n, extras=['node_tree'])

    # Set parent and location
    for n in lib_tree.nodes:
        nn = tree.nodes.get(n.name)

        if n.parent != None:
            nn_parent = tree.nodes.get(n.parent.name)
            if nn and nn_parent:
                nn.parent = nn_parent
                nn_parent.location = n.parent.location.copy()

        if nn: nn.location = n.location.copy()

    # Remove invalid nodes
    for n in reversed(tree.nodes):
        if n not in valid_nodes:
            tree.nodes.remove(n)

    # Socket props that cannot be copied
    socket_exception_props = ['draw', 'from_socket', 'identifier', 'in_out', 'index', 'init_socket', 'item_type', 'parent', 'position', 'type', 'draw_color', 'is_output']

    # Create new inputs
    cur_input_names = [inp.name for inp in get_tree_inputs(tree)]
    new_input_default_dict = {}
    for inp in get_tree_inputs(lib_tree):
        if inp.name not in cur_input_names:
            description = inp.description if hasattr(inp, 'description') else ''
            ninp = new_tree_input(tree, inp.name, inp.bl_socket_idname, description)
            # NOTE: Reverse is needed because some prop need to be set first, probably not the best solution
            copy_id_props(inp, ninp, socket_exception_props, reverse=True)
            new_input_default_dict[ninp.name] = inp.default_value
        else: cur_input_names.remove(inp.name)

    # Remove remaining inputs
    for inp in reversed(get_tree_inputs(tree)):
        if inp.name in cur_input_names:
            remove_tree_input(tree, inp)
    
    # Create new outputs
    cur_output_names = [outp.name for outp in get_tree_outputs(tree)]
    for outp in get_tree_outputs(lib_tree):
        if outp.name not in cur_output_names:
            description = outp.description if hasattr(outp, 'description') else ''
            noutp = new_tree_output(tree, outp.name, outp.bl_socket_idname, description)
            # NOTE: Reverse is needed because some prop need to be set first, probably not the best solution
            copy_id_props(outp, noutp, socket_exception_props, reverse=True)
        else: cur_output_names.remove(outp.name)

    # Remove remaining outputs
    for outp in reversed(get_tree_outputs(tree)):
        if outp.name in cur_output_names:
            remove_tree_output(tree, outp)

    # TODO: What if socket has different type but same name

    # Reorder inputs and outputs
    if is_bl_newer_than(4):
        for i, item in enumerate(lib_tree.interface.items_tree):
            cur_i = [ci for ci, citem in enumerate(tree.interface.items_tree) if citem.name == item.name and citem.in_out == item.in_out][0]
            if i != cur_i:
                cur_item = tree.interface.items_tree[cur_i]
                tree.interface.move(cur_item, i)
    else:
        # Reorder inputs
        for i, inp in enumerate(lib_tree.inputs):
            cur_i = [ci for ci, cinp in enumerate(tree.inputs) if cinp.name == inp.name][0]
            if i != cur_i:
                tree.inputs.move(cur_i, i)

        # Reorder outputs
        for i, outp in enumerate(lib_tree.outputs):
            cur_i = [ci for ci, coutp in enumerate(tree.outputs) if coutp.name == outp.name][0]
            if i != cur_i:
                tree.outputs.move(cur_i, i)

    # TODO: Check connection after reorders

    # Create links
    for l in lib_tree.links:

        from_node = tree.nodes.get(l.from_node.name)
        to_node = tree.nodes.get(l.to_node.name)

        # Get from socket index
        from_index = -1
        for i, soc in enumerate(l.from_node.outputs):
            if soc == l.from_socket:
                from_index = i
                break

        # Get to socket index
        to_index = -1
        for i, soc in enumerate(l.to_node.inputs):
            if soc == l.to_socket:
                to_index = i
                break

        # Create the link
        try: tree.links.new(from_node.outputs[from_index], to_node.inputs[to_index])
        except Exception as e: print(e)

    # Create info frames
    create_info_nodes(tree)

    # Set default value for newly created inputs
    if new_input_default_dict:
        for ng in bpy.data.node_groups:
            for n in ng.nodes:
                if n.type == 'GROUP' and n.node_tree and n.node_tree == tree:
                    for name, default_value in new_input_default_dict.items():
                        n.inputs[name].default_value = default_value
        for mat in bpy.data.materials:
            if not mat.node_tree: continue
            for n in mat.node_tree.nodes:
                if n.type == 'GROUP' and n.node_tree and n.node_tree == tree:
                    for name, default_value in new_input_default_dict.items():
                        n.inputs[name].default_value = default_value

@persistent
def update_node_tree_libs(name):
    T = time.time()

    filepaths = []
    filepaths.append(get_addon_filepath() + "lib.blend")
    if is_bl_newer_than(2, 81): filepaths.append(get_addon_filepath() + "lib_281.blend")
    if is_bl_newer_than(2, 82): filepaths.append(get_addon_filepath() + "lib_282.blend")

    for fp in filepaths:
        if bpy.data.filepath == fp: return

    tree_names = []
    existing_lib_names = []
    existing_actual_names = []
    missing_groups = []

    for ng in bpy.data.node_groups:

        if hasattr(ng, 'is_missing') and ng.is_missing:
            missing_groups.append(ng.name)
            print("INFO: '" + ng.name + "' is missing! Trying to reload it from library again...")
            continue

        m = re.match(r'^(~yPL .+?)(?:_Copy?)?(?:\.\d{3}?)?$', ng.name)
        if not m: continue
        if m.group(1) not in existing_lib_names:
            existing_lib_names.append(m.group(1))
        if ng.name not in existing_actual_names:
            existing_actual_names.append(ng.name)

    # Fix missing groups
    if any(missing_groups):

        # Load missing node groups
        for fp in filepaths:
            with bpy.data.libraries.load(fp) as (data_from, data_to):
                for ng in data_from.node_groups:
                    if ng not in missing_groups: continue
                    fixed_trees = [n for n in bpy.data.node_groups if n.name == ng and not n.is_missing]
                    if not fixed_trees:
                        data_to.node_groups.append(ng)

        # Fix missing trees
        problematic_trees = []
        for ng in bpy.data.node_groups:
            if hasattr(ng, 'yp') and ng.yp.is_ypaint_node:
                problematic_trees = fix_missing_lib_trees(ng, problematic_trees)

        # Remove problematic trees
        for pt in problematic_trees:
            remove_datablock(bpy.data.node_groups, pt)

    if not existing_lib_names: return

    # Load node groups
    for fp in filepaths:
        with bpy.data.libraries.load(fp) as (data_from, data_to):
            from_ngs = data_from.node_groups
            to_ngs = data_to.node_groups
            for ng in from_ngs:
                if ng in existing_lib_names:
                    tree_names.append(ng)
                    to_ngs.append(ng)

    update_names = []
    lib_trees = []

    for name in tree_names:

        lib_tree = [n for n in bpy.data.node_groups if re.search(r'^' + re.escape(name) + r'(?:\.\d{3}?)?$', n.name) and n.name not in existing_actual_names]
        if lib_tree: lib_tree = lib_tree[0]
        else: continue
        lib_trees.append(lib_tree)

        cur_trees = [n for n in bpy.data.node_groups if re.search(r'^' + re.escape(name) + r'(?:_Copy?)?(?:\.\d{3}?)?$', n.name) and n.name in existing_actual_names]

        for cur_tree in cur_trees:
            # Check lib tree revision
            cur_ver = get_lib_revision(cur_tree)
            lib_ver = get_lib_revision(lib_tree)

            if lib_ver > cur_ver:

                if name not in update_names:
                    update_names.append(name)

                # Check for group inside group
                update_names = get_inside_group_update_names(lib_tree, update_names)

                # Flip tangent if tangent process is updated to ver 1
                if name == TANGENT_PROCESS and cur_ver == 0 and lib_ver == 1:
                    flip_tangent_sign()

                print('INFO: Updating Node group', name, 'to revision', str(lib_ver) + '!')

    for name in tree_names:

        # Get library tree
        lib_tree = [n for n in bpy.data.node_groups if re.search(r'^' + re.escape(name) + r'(?:\.\d{3}?)?$', n.name) and n.name not in existing_actual_names]
        if lib_tree: lib_tree = lib_tree[0]
        else: continue

        if name not in update_names: continue

        if lib_tree.name != name:
            cur_tree = bpy.data.node_groups.get(name)
            copy_lib_tree_contents(cur_tree, lib_tree, lib_trees)
        else:

            #cur_trees = [n for n in bpy.data.node_groups if n.name.startswith(name) and n.name != name]
            cur_trees = [n for n in bpy.data.node_groups if re.search(r'^' + re.escape(name) + r'(?:_Copy?)?(?:\.\d{3}?)?$', n.name) and n.name in existing_actual_names]

            for cur_tree in cur_trees:

                used_nodes = []
                parent_trees = []

                # Search for tree usages
                for mat in bpy.data.materials:
                    if not mat.node_tree: continue
                    for node in mat.node_tree.nodes:
                        if node.type == 'GROUP' and node.node_tree == cur_tree:
                            used_nodes.append(node)
                            parent_trees.append(mat.node_tree)

                for group in bpy.data.node_groups:
                    for node in group.nodes:
                        if node.type == 'GROUP' and node.node_tree == cur_tree:
                            used_nodes.append(node)
                            parent_trees.append(group)

                if used_nodes:

                    lib_ver = get_lib_revision(lib_tree)

                    for i, node in enumerate(used_nodes):
                        cur_tree = node.node_tree
                        cur_ver = get_lib_revision(cur_tree)

                        copy_lib_tree_contents(cur_tree, lib_tree, lib_trees)

                        # Hemi revision 1 has normal input
                        if name == HEMI and cur_ver == 0 and lib_ver == 1:
                            geom = parent_trees[i].nodes.get(GEOMETRY)
                            if geom: parent_trees[i].links.new(geom.outputs['Normal'], node.inputs['Normal'])

    # Remove lib trees
    for lib_tree in lib_trees:
        remove_datablock(bpy.data.node_groups, lib_tree)

    # Remove temporary libraries (Doesn't work with Blender 2.79)
    if is_bl_newer_than(2, 80):
        for l in reversed(bpy.data.libraries):
            if l.filepath in filepaths:
                bpy.data.batch_remove(ids=(l,))

    print('INFO: ' + get_addon_title() + ' Node group libraries are checked in', '{:0.2f}'.format((time.time() - T) * 1000), 'ms!')

class YUpdateYPTrees(bpy.types.Operator):
    bl_idname = "wm.y_update_yp_trees"
    bl_label = "Update " + get_addon_title() + " Node Groups"
    bl_description = "Update " + get_addon_title() + " node groups to newest version"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return True

    def execute(self, context):
        update_node_tree_libs('')
        update_routine('')
        return {'FINISHED'}

class YDisableLegacyAlpha(bpy.types.Operator):
    bl_idname = "wm.y_disable_legacy_channel_alpha"
    bl_label = "Disable Legacy Alpha"
    bl_description = "Disable legacy channel's alpha"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return get_active_ypaint_node()

    def execute(self, context):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp

        for ch in yp.channels:
            if ch.enable_alpha:
                ch.enable_alpha = False

        return {'FINISHED'}


def remove_smooth_bump_setup(check_io=True):
    # Get all yp trees
    yp_trees = [ng for ng in bpy.data.node_groups if hasattr(ng, 'yp') and ng.yp.is_ypaint_node]

    for tree in yp_trees:
        yp = tree.yp

        # Get normal channel
        # NOTE: `NORMAL` type is replaced with `VECTOR`
        norm_chs = [ch for ch in yp.channels if ch.type == 'VECTOR']
        norm_ch = norm_chs[0] if any(norm_chs) else None

        # NOTE: Smooth bump used to be enabled by default
        if norm_ch and (norm_ch.enable_smooth_bump or (version_tuple(yp.version) < (3, 0, 0) and 'enable_smooth_bump' not in norm_ch)):

            norm_ch_idx = get_channel_index(norm_ch)

            # Get object dimension and volume
            dimension = None
            volume = None
            mats = get_materials_using_yp(yp)
            mat = mats[0] if len(mats) > 0 else None
            if mat:
                objs = get_all_objects_with_same_materials(mat)
                if objs:
                    dimensions = 0
                    volumes = 0
                    for obj in objs:
                        volumes += (obj.dimensions.x + obj.dimensions.y + obj.dimensions.z) / 3
                        dimensions += obj.dimensions.x * obj.dimensions.y * obj.dimensions.z
                    dimension = dimensions # / len(objs)
                    volume = volumes # / len(objs)

                # Check if material use subsurface scattering
                sss_enabled = False
                outp = get_material_output(mat)
                if outp:
                    bsdf = get_closest_bsdf_backward(outp, ['BSDF_PRINCIPLED'])
                    if bsdf:
                        inp = bsdf.inputs.get('Subsurface Weight') if is_bl_newer_than(4) else bsdf.inputs.get('Subsurface')
                        if inp and (inp.default_value > 0.0 or len(inp.links) > 0):
                            sss_enabled = True
            
            for layer in yp.layers:
                try: ch = layer.channels[norm_ch_idx]
                except: continue
                layer_tree = get_tree(layer)

                if ch.normal_map_type in {'BUMP_MAP', 'BUMP_NORMAL_MAP'} and dimension != None and volume != None:

                    # NOTE: Smooth bump is originally tested on default cube, which has volume of 8 blender units and dimension of 2
                    # These values are fine tuned to closer results based on old models
                    multiplier = 1
                    if layer.type == 'COLOR' and ch.enable_transition_bump and sss_enabled:
                        multiplier = volume / 16
                    elif layer.type == 'IMAGE' and not norm_ch.enable_subdiv_setup:
                        multiplier = dimension / 2
                    elif layer.type == 'NOISE' and sss_enabled: 
                        multiplier = volume / 32
                    elif layer.type != 'IMAGE': 
                        multiplier = volume / 8

                    height = get_entity_prop_value(ch, 'bump_distance')
                    set_entity_prop_value(ch, 'bump_distance', height * multiplier)
                    height = get_entity_prop_value(ch, 'transition_bump_distance')
                    set_entity_prop_value(ch, 'transition_bump_distance', height * multiplier)

                # Move all sources out of source group
                disable_layer_source_tree(layer)
                disable_channel_source_tree(layer, norm_ch, ch, rearrange=False)

                for mask in layer.masks:
                    disable_mask_source_tree(layer, mask)
                    remove_node(layer_tree, mask, 'uv_neighbor')
                    #check_mask_mix_nodes(layer, layer_tree, mask, ch)

                    # Remove decal alpha
                    for letter in nsew_letters:
                        remove_node(layer_tree, mask, 'decal_alpha_' + letter)
                
                # Remove neighbor UV
                remove_node(layer_tree, layer, 'uv_neighbor')
                remove_node(layer_tree, ch, 'uv_neighbor')

                # Remove linear_1
                remove_node(layer_tree, ch, 'linear_1')

                # Remove decal alpha
                for letter in nsew_letters:
                    remove_node(layer_tree, ch, 'decal_alpha_' + letter)

                if ch.normal_map_type in {'BUMP_MAP', 'BUMP_NORMAL_MAP'}:
                    # Get image and change the interpolation to Cubic
                    if layer.type == 'IMAGE':
                        source = layer_tree.nodes.get(layer.source)
                        if source: source.interpolation = 'Cubic' 

                    for mask in layer.masks:
                        # Get image and change the interpolation to Cubic
                        if mask.type == 'IMAGE':
                            source = layer_tree.nodes.get(mask.source)
                            if source: source.interpolation = 'Cubic' 

            # Disable smooth bump
            yp.halt_update = True
            norm_ch.enable_smooth_bump = False
            yp.halt_update = False

            if check_io:
                check_all_channel_ios(yp)

            print("INFO: Smooth bump on "+tree.name+" is now disabled!")

class YUpdateRemoveSmoothBump(bpy.types.Operator):
    bl_idname = "wm.y_update_remove_smooth_bump"
    bl_label = "Remove Smooth Bump"
    bl_description = "Smooth(er) bump is no longer supported, remove it to continue"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return get_active_ypaint_node()

    def execute(self, context):
        remove_smooth_bump_setup()
        return {'FINISHED'}

def register():
    bpy.utils.register_class(YUpdateYPTrees)
    bpy.utils.register_class(YDisableLegacyAlpha)
    bpy.utils.register_class(YUpdateRemoveSmoothBump)

    bpy.app.handlers.load_post.append(update_node_tree_libs)
    bpy.app.handlers.load_post.append(update_routine)

def unregister():
    bpy.utils.unregister_class(YUpdateYPTrees)
    bpy.utils.unregister_class(YDisableLegacyAlpha)
    bpy.utils.unregister_class(YUpdateRemoveSmoothBump)

    bpy.app.handlers.load_post.remove(update_node_tree_libs)
    bpy.app.handlers.load_post.remove(update_routine)
