import bpy, time, os, math, numpy, tempfile, bmesh
from bpy.props import *
from .common import *
from .subtree import *
from .input_outputs import *
from .node_connections import *
from . import lib, layer_common, ImageAtlas, UDIM, image_ops, mask_common, vector_displacement, vector_displacement_lib, displacement_common

BL28_HACK = True

TEMP_VCOL = '__temp__vcol__'
TEMP_VCOL_1 = '__temp__vcol__1'
TEMP_WIRE_UV = '__temp__wire_uv__'
TEMP_WIRE_SCALE_UV = '__temp__wire_scale_uv__'
TEMP_CURV_VCOL = '__temp__curvature_vcol__'
TEMP_CURV_IMAGE = '__temp__curvature_image__'

# Per pixel curvature settings
CURV_SPREAD = 0.5
CURV_GAIN = 0.75
CURV_SATURATION = math.radians(135.0)
CURV_FEATURE_MIN = math.radians(20.0)
CURV_FEATURE_MAX = math.radians(45.0)
TEMP_EMISSION = '_TEMP_EMI_'

BAKE_PROBLEMATIC_MODIFIERS = {
    'MIRROR',
    'SOLIDIFY',
    'ARRAY',
}

JOIN_PROBLEMATIC_TEXCOORDS = {
    'Object',
    'Generated',
}

EMPTY_IMG_NODE = '___EMPTY_IMAGE__'
ACTIVE_UV_NODE = '___ACTIVE_UV__'
TEMP_EMIT_WHITE = '__EMIT_WHITE__'
TEMP_MATERIAL = '__TEMP_MATERIAL_'

blur_type_labels = {
    'NOISE' : 'Noise',
    'FLAT' : 'Flat',
    'TENT' : 'Tent',
    'QUAD' : 'Quadratic',
    'CUBIC' : 'Cubic',
    'GAUSS' : 'Gaussian',
    'FAST_GAUSS' : 'Fast Gaussian',
    'CATROM' : 'Catrom',
    'MITCH' : 'Mitch',
}

def get_problematic_modifiers(obj):
    pms = []

    for m in obj.modifiers:
        if m.type in BAKE_PROBLEMATIC_MODIFIERS:
            # Mirror modifier is not problematic if mirror uv is used
            if m.type == 'MIRROR':
                if not m.use_mirror_u and not m.use_mirror_v:
                    if is_bl_newer_than(2, 80):
                        if m.offset_u == 0.0 and m.offset_v == 0.0:
                            pms.append(m)
                    else: pms.append(m)
            else: pms.append(m)

    return pms

''' Search for texcoord node that output join problematic texcoords outside yp '''
def search_join_problematic_texcoord(tree, node):
    for inp in node.inputs:
        for link in inp.links:
            from_node = link.from_node
            from_socket = link.from_socket
            if from_node.type == 'TEX_COORD' and from_socket.name in JOIN_PROBLEMATIC_TEXCOORDS:
                return True
            elif node.type == 'GROUP' and node.node_tree and not node.node_tree.yp.is_ypaint_node:
                output = [n for n in node.node_tree.nodes if n.type == 'GROUP_OUTPUT' and n.is_active_output]
                if output:
                    if search_join_problematic_texcoord(node.node_tree, output[0]):
                        return True
            if search_join_problematic_texcoord(tree, from_node):
                return True

    return False

def get_compositor_node_tree(scene):
    if not is_bl_newer_than(5):
        return scene.node_tree
    
    return scene.compositing_node_group

def get_compositor_output_node(tree):
    node_type = 'GROUP_OUTPUT' if is_bl_newer_than(5) else 'COMPOSITE'
    for n in tree.nodes:
        if n.type == node_type:
            return n

    # Create new compositor output if there's none
    if is_bl_newer_than(5):
        n = tree.nodes.new('NodeGroupOutput')
        if 'Image' not in n.inputs:
            new_tree_output(tree, 'Image', 'NodeSocketColor')
    else: n = tree.nodes.new('CompositorNodeComposite')

    return n

def is_there_any_mismatched_attribute_types(objs):
    # Get number of attributes founds
    attr_counts = {}
    for obj in objs:
        for attr in obj.data.attributes:
            if attr.name not in attr_counts:
                attr_counts[attr.name] = 1
            else:
                attr_counts[attr.name] += 1
    
    # Get the same attribute used in all objects
    same_attrs = []
    for name, count in attr_counts.items():
        if count == len(objs):
            same_attrs.append(name)
            
    # Is there any mismatched type data
    for name in same_attrs:
        data_type = ''
        domain = ''
        for obj in objs:
            attr = obj.data.attributes[name]
            
            if data_type == '':
                data_type = attr.data_type
            elif data_type != attr.data_type:
                return True
            
            if domain == '':
                domain = attr.domain
            elif domain != attr.domain:
                return True

    return False

def is_join_objects_problematic(yp, mat=None):
    for layer in yp.layers:
        if not layer.enable: continue

        for mask in layer.masks:
            if not mask.enable: continue
            if mask.type in {'VCOL', 'HEMI', 'COLOR_ID'}: 
                continue
            if mask.texcoord_type in JOIN_PROBLEMATIC_TEXCOORDS or mask.type in {'OBJECT_INDEX'}:
                print('INFO: Merged bake is not happening because there\'s object index mask')
                return True

        if layer.type in {'VCOL', 'COLOR', 'BACKGROUND', 'HEMI', 'GROUP'}: 
            continue
        if layer.texcoord_type in JOIN_PROBLEMATIC_TEXCOORDS:
            print('INFO: Merged bake is not happening because there\'s problematic texcoord used')
            return True

    if mat:
        output = get_material_output(mat)
        if output: 
            if search_join_problematic_texcoord(mat.node_tree, output):
                print('INFO: Merged bake is not happening because there\'s problematic texcoord used outside node')
                return True

        # Check for mismatched color attribute data
        if is_bl_newer_than(3, 2):
            objs = get_all_objects_with_same_materials(mat, True)
            if is_there_any_mismatched_attribute_types(objs):
                print('INFO: Merged bake is not happening because there\'s mismatched attribute data types')
                return True

    return False

def get_mesh_corner_arrays(me):
    # Vertex positions, faces, edges, corners and corner normals as arrays
    nv, ne, npf, nl = len(me.vertices), len(me.edges), len(me.polygons), len(me.loops)
    co = numpy.empty(nv * 3, dtype=numpy.float32); me.vertices.foreach_get('co', co); co.shape = (-1, 3)
    ls = numpy.empty(npf, dtype=numpy.int64); me.polygons.foreach_get('loop_start', ls)
    lt = numpy.empty(npf, dtype=numpy.int64); me.polygons.foreach_get('loop_total', lt)
    ev = numpy.empty(ne * 2, dtype=numpy.int64); me.edges.foreach_get('vertices', ev); ev.shape = (-1, 2)
    le = numpy.empty(nl, dtype=numpy.int64); me.loops.foreach_get('edge_index', le)
    lv = numpy.empty(nl, dtype=numpy.int64); me.loops.foreach_get('vertex_index', lv)

    cn = numpy.empty(nl * 3, dtype=numpy.float32)
    if is_bl_newer_than(4, 1):
        me.corner_normals.foreach_get('vector', cn)
    else:
        me.calc_normals_split()
        me.loops.foreach_get('normal', cn)
    cn.shape = (-1, 3)

    return co, ls, lt, ev, le, lv, cn

def get_welded_edge_corners(co, ev, le, lv, lp):
    # Weld coincident vertices first, meshes stitched from unwelded pieces
    # (like clothing panels) would otherwise read as flat along their seams
    key = numpy.round(co.astype(numpy.float64) * 1e5).astype(numpy.int64)
    _, weld = numpy.unique(key, axis=0, return_inverse=True)
    weld = weld.ravel()

    # Pair up the corners of the two faces meeting at each welded edge
    nl = len(lv)
    epair = numpy.sort(weld[ev], axis=1)[le]
    order = numpy.lexsort((epair[:, 1], epair[:, 0]))
    ep_sorted = epair[order]
    change = numpy.empty(nl, dtype=bool)
    change[0] = True
    change[1:] = (ep_sorted[1:] != ep_sorted[:-1]).any(axis=1)
    starts = numpy.flatnonzero(change)
    lens = numpy.diff(numpy.append(starts, nl))
    s2 = starts[lens == 2]
    l1 = order[s2]
    l2 = order[s2 + 1]
    valid = lp[l1] != lp[l2]

    return weld, l1[valid], l2[valid]

def fill_curvature_vcol(obj, distance, vcol_name):
    # Curvature from how much the shading normals bend, so custom normals are
    # respected. Bending inside each face and sharp turns between faces both
    # count, averaged over the corners sharing a vertex and a normal. The
    # distance is the radius where the result saturates
    me = obj.data
    nv, ne, npf, nl = len(me.vertices), len(me.edges), len(me.polygons), len(me.loops)
    if nv == 0 or ne == 0 or npf == 0: return

    fn = numpy.empty(npf * 3, dtype=numpy.float32); me.polygons.foreach_get('normal', fn); fn.shape = (-1, 3)
    area = numpy.empty(npf, dtype=numpy.float32); me.polygons.foreach_get('area', area)
    co, ls, lt, ev, le, lv, cn = get_mesh_corner_arrays(me)
    lp = numpy.repeat(numpy.arange(npf), lt)

    # Next corner in the same face, each corner and its next one form a face edge
    nxt = numpy.arange(1, nl + 1)
    nxt[ls + lt - 1] = ls

    weld, l1, l2 = get_welded_edge_corners(co, ev, le, lv, lp)

    # Corners sharing a welded vertex and a normal form one smooth group
    gkey = numpy.column_stack((weld[lv], numpy.round(cn * 1e3).astype(numpy.int64)))
    _, grp = numpy.unique(gkey, axis=0, return_inverse=True)
    grp = grp.ravel()
    ng = grp.max() + 1

    # How much the normals spread out across each face, positive when convex
    border = numpy.cross(co[lv[nxt]] - co[lv], fn[lp])
    flux = ((cn + cn[nxt]) * 0.5 * border).sum(-1)
    fflux = numpy.zeros(npf, dtype=numpy.float64)
    numpy.add.at(fflux, lp, flux)

    acc = numpy.zeros(ng, dtype=numpy.float64)
    numpy.add.at(acc, grp, (fflux / lt)[lp])

    # Signed angle between the normals on each side of an edge, weighted by
    # its length. Smooth edges have none since their normals match
    n1 = cn[l1] + cn[nxt[l1]]
    n2 = cn[l2] + cn[nxt[l2]]
    n1 /= numpy.maximum(numpy.linalg.norm(n1, axis=1), 1e-12)[:, None]
    n2 /= numpy.maximum(numpy.linalg.norm(n2, axis=1), 1e-12)[:, None]
    angle = numpy.arccos((n1 * n2).sum(-1).clip(-1.0, 1.0))
    convex = ((n2 - n1) * border[l1]).sum(-1) > 0.0
    sign = numpy.where(convex, 1.0, -1.0)
    elen = numpy.linalg.norm(co[lv[l1]] - co[lv[nxt[l1]]], axis=1)
    w = sign * angle * elen

    # Edges that only meet through the weld are either sewn junctions or
    # shading splits along sharp edges: junctions crease inward, so only
    # their concave side counts, while splits stay with the shading intent
    same_edge = le[l1] == le[l2]
    w = numpy.where(same_edge | ~convex, w, 0.0)

    # Split each crease between the corners at both ends on both sides, then
    # divide by the area around each group so the units are one per length
    for l in (l1, nxt[l1], l2, nxt[l2]):
        numpy.add.at(acc, grp[l], w * 0.25)
    garea = numpy.zeros(ng, dtype=numpy.float64)
    numpy.add.at(garea, grp, (area / lt)[lp])
    garea = numpy.maximum(garea / 3.0, 1e-12)

    k = acc / (4.0 * garea)
    signal = numpy.clip(k * distance, -1.0, 1.0)

    # One relaxation pass with the neighbors evens out the response of
    # coarse meshes whose vertices are far apart
    gpair = numpy.unique(numpy.sort(numpy.column_stack((grp, grp[nxt])), axis=1), axis=0)
    gpair = gpair[gpair[:, 0] != gpair[:, 1]]
    g1, g2 = gpair[:, 0], gpair[:, 1]
    nbr = numpy.zeros(ng, dtype=numpy.float64)
    cnt = numpy.zeros(ng, dtype=numpy.float64)
    numpy.add.at(nbr, g1, signal[g2])
    numpy.add.at(nbr, g2, signal[g1])
    numpy.add.at(cnt, g1, 1.0)
    numpy.add.at(cnt, g2, 1.0)
    has_nbr = cnt > 0
    signal[has_nbr] = 0.5 * signal[has_nbr] + 0.5 * (nbr[has_nbr] / cnt[has_nbr])

    vcol = new_vertex_color(obj, vcol_name, data_type='FLOAT_COLOR', domain='CORNER')
    if not vcol or len(vcol.data) != nl: return
    rgba = numpy.empty((nl, 4), dtype=numpy.float32)
    rgba[:, 0] = rgba[:, 1] = rgba[:, 2] = 0.5 + 0.5 * signal[grp]
    rgba[:, 3] = 1.0
    vcol.data.foreach_set('color', rgba.ravel())

# Per pixel curvature measures how much the surface turns at every texel by
# summing the signed angle of each nearby mesh edge, weighted by its length and
# a gaussian of the distance to the texel. Strong creases add a crisp line plus
# a halo that fades across the faces either side, gentle bends add plain
# curvature. Everything is computed from the mesh, so no rays are cast

def get_curvature_cell_keys(c):
    return (c[:, 0] * 2000003 + c[:, 1]) * 2000033 + c[:, 2]

def get_curvature_edge_data(co, ls, lt, ev, le, lv, cn, face_scale):
    nl = len(lv); npf = len(ls)
    lp = numpy.repeat(numpy.arange(npf), lt)
    nxt = numpy.arange(1, nl + 1)
    nxt[ls + lt - 1] = ls

    # Face normals and areas from the world positions
    cr = numpy.cross(co[lv], co[lv[nxt]])
    fv = numpy.stack([numpy.bincount(lp, cr[:, i], npf) for i in range(3)], 1)
    flen = numpy.linalg.norm(fv, axis=1)
    fn = fv / numpy.maximum(flen, 1e-12)[:, None]
    area = flen * 0.5

    weld, l1, l2 = get_welded_edge_corners(co, ev, le, lv, lp)
    f1, f2 = lp[l1], lp[l2]

    pa = co[lv[l1]]
    evec = co[lv[nxt[l1]]] - pa
    elen = numpy.linalg.norm(evec, axis=1)
    outward = numpy.cross(evec, fn[f1])
    outward /= numpy.maximum(numpy.linalg.norm(outward, axis=1), 1e-12)[:, None]

    # Signed turn between the averaged shading normals of both faces, so
    # custom normals that flatten or round off the faces are respected
    fsn = numpy.zeros((npf, 3))
    numpy.add.at(fsn, lp, cn)
    n1 = fsn[f1] / numpy.maximum(numpy.linalg.norm(fsn[f1], axis=1), 1e-12)[:, None]
    n2 = fsn[f2] / numpy.maximum(numpy.linalg.norm(fsn[f2], axis=1), 1e-12)[:, None]
    angle = numpy.arccos((n1 * n2).sum(-1).clip(-1, 1))
    angle = numpy.where(((n2 - n1) * outward).sum(-1) > 0, angle, -angle)

    edge_n = fn[f1] + fn[f2]
    edge_n /= numpy.maximum(numpy.linalg.norm(edge_n, axis=1), 1e-12)[:, None]

    # Edges only met through the weld are sewn junctions
    junction = le[l1] != le[l2]

    # The share of the turn where the shading normal jumps stays crisp, the
    # rest is smooth turning spread over the faces either side
    same_end = weld[lv[l2]] == weld[lv[l1]]
    l2a = numpy.where(same_end, l2, nxt[l2])
    l2b = numpy.where(same_end, nxt[l2], l2)
    da = (cn[l1] * cn[l2a]).sum(-1).clip(-1, 1)
    db = (cn[nxt[l1]] * cn[l2b]).sum(-1).clip(-1, 1)
    hard = junction | (numpy.maximum(1 - da, 1 - db) > 1e-4)
    jump = 0.5 * (numpy.arccos(da) + numpy.arccos(db))
    crisp = numpy.where(junction, 1.0, numpy.clip(jump / numpy.maximum(numpy.abs(angle), 1e-9), 0, 1))

    face_h = (area[f1] + area[f2]) / numpy.maximum(elen, 1e-12)

    # Object scale per edge, so the distance means the same as in object space
    scale = face_scale[f1]

    return {
        'pa': pa, 'evec': evec, 'elen': elen, 'edge_n': edge_n, 'angle': angle,
        'junction': junction, 'hard': hard, 'crisp': crisp, 'face_h': face_h, 'scale': scale
    }

def get_curvature_level_weights(ed, sigma0, distance):
    # Every edge contributes to a few kernel widths, sigma0 * 2 ** level, so
    # gather its weight per level to measure each width only once
    angle = ed['angle']; crisp = ed['crisp']; face_h = ed['face_h']
    distance = distance * ed['scale']

    # Junctions crease inward only
    use = numpy.where(ed['junction'] & (angle > 0), 0.0, angle)

    # Strong bends and shading breaks are features that get a halo
    t = numpy.clip((numpy.abs(angle) - CURV_FEATURE_MIN) / (CURV_FEATURE_MAX - CURV_FEATURE_MIN), 0, 1)
    feature = numpy.maximum(t * t * (3 - 2 * t), numpy.where(ed['hard'], crisp, 0.0))

    # The halo averages widths up to the distance, or the faces either side
    top = numpy.maximum(distance, face_h)
    count = numpy.floor(numpy.log2(numpy.maximum(top / sigma0, 1)) + 1e-6) + 1

    weights = {}
    def add(levels, w):
        for level in numpy.unique(levels):
            sel = levels == level
            if level not in weights: weights[level] = numpy.zeros(len(angle))
            weights[level][sel] += w[sel]

    def spread_levels(sigma, base):
        return base + numpy.ceil(numpy.log2(numpy.maximum(sigma, CURV_SPREAD * face_h) / sigma) - 1e-9).astype(numpy.int64)

    for i in range(int(count.max())):
        sigma = sigma0 * 2.0 ** i
        f = numpy.where(count > i, feature / count, 0.0) * math.sqrt(2 * math.pi) * sigma / CURV_SATURATION
        add(numpy.full(len(angle), i), use * crisp * f)
        add(spread_levels(sigma, i), use * (1 - crisp) * f)

    g = (1 - feature) * CURV_GAIN * distance
    add(numpy.zeros(len(angle), numpy.int64), use * crisp * g)
    add(spread_levels(sigma0, 0), use * (1 - crisp) * g)

    return weights

def measure_curvature_edges(points, normals, ed, weights, sigma, chunk=1024):
    # Sum of weight * length * gaussian over the edges near every point, only
    # counting edges that face the same way so thin walls stay apart
    out = numpy.zeros(len(points))
    keep = numpy.abs(weights) > 1e-12
    if not keep.any() or len(points) == 0: return out

    A, E, L = ed['pa'][keep], ed['evec'][keep], ed['elen'][keep]
    NE, W = ed['edge_n'][keep], weights[keep]

    # Split edges into pieces no longer than half a sigma
    k = numpy.maximum(numpy.ceil(L / (0.5 * sigma)), 1).astype(numpy.int64)
    idx = numpy.repeat(numpy.arange(len(L)), k)
    j = numpy.arange(len(idx)) - numpy.repeat(numpy.cumsum(k) - k, k)
    sp = A[idx] + E[idx] * ((j + 0.5) / k[idx])[:, None]
    sw = W[idx] * L[idx] / k[idx]
    sn = NE[idx]

    # Merge the pieces into half sigma voxels per normal direction
    ax = numpy.abs(sn).argmax(1)
    nb = ax * 2 + (sn[numpy.arange(len(sn)), ax] < 0)
    vkey = get_curvature_cell_keys(numpy.floor(sp / (0.5 * sigma)).astype(numpy.int64)) * 8 + nb
    _, inv = numpy.unique(vkey, return_inverse=True)
    inv = inv.ravel()
    nvx = inv.max() + 1
    aw = numpy.abs(sw) + 1e-12
    va = numpy.bincount(inv, aw, nvx)
    vw = numpy.bincount(inv, sw, nvx)
    vp = numpy.stack([numpy.bincount(inv, sp[:, c] * aw, nvx) for c in range(3)], 1) / va[:, None]
    vn = numpy.stack([numpy.bincount(inv, sn[:, c] * aw, nvx) for c in range(3)], 1)
    vn /= numpy.maximum(numpy.linalg.norm(vn, axis=1), 1e-12)[:, None]

    # Points and voxels hashed into cells of three sigma, each point cell
    # gathers the voxels of its neighbor cells as one dense block
    size = 3 * sigma
    vck = get_curvature_cell_keys(numpy.floor(vp / size).astype(numpy.int64))
    vo = numpy.argsort(vck)
    vck_s = vck[vo]
    pcell = numpy.floor(points / size).astype(numpy.int64)
    pck = get_curvature_cell_keys(pcell)
    po = numpy.argsort(pck)
    pck_s = pck[po]
    pst = numpy.flatnonzero(numpy.r_[True, pck_s[1:] != pck_s[:-1]])
    pen = numpy.r_[pst[1:], len(po)]
    offs = numpy.array([(x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1)])
    nk = get_curvature_cell_keys((pcell[po[pst]][:, None, :] + offs[None]).reshape(-1, 3)).reshape(len(pst), 27)
    lo = numpy.searchsorted(vck_s, nk)
    hi = numpy.searchsorted(vck_s, nk, 'right')

    vp32 = vp.astype(numpy.float32)
    vn32 = vn.astype(numpy.float32)
    vw32 = (vw / (2 * math.pi * sigma * sigma)).astype(numpy.float32)
    vsq = (vp32 * vp32).sum(1)
    p32 = points.astype(numpy.float32)
    n32 = normals.astype(numpy.float32)
    inv2s2 = numpy.float32(1.0 / (2 * sigma * sigma))

    for c in range(len(pst)):
        m = hi[c] > lo[c]
        if not m.any(): continue
        vi = vo[numpy.concatenate([numpy.arange(a, b) for a, b in zip(lo[c][m], hi[c][m])])]
        P_, N_, W_, Q_ = vp32[vi], vn32[vi], vw32[vi], vsq[vi]
        cell_points = po[pst[c]:pen[c]]
        for r in range(0, len(cell_points), chunk):
            pi = cell_points[r:r + chunk]
            T = p32[pi]
            d2 = (T * T).sum(1)[:, None] + Q_[None, :] - 2 * (T @ P_.T)
            g = numpy.exp(-numpy.maximum(d2, 0) * inv2s2)
            g *= numpy.clip((n32[pi] @ N_.T + 0.1) * 2.5, 0, 1)
            out[pi] = g @ W_

    return out

def interpolate_curvature_grid(values, step, P, N, M, threshold, ty, tx):
    # Bilinear interpolation from the step spaced grid samples to the texels
    # ty, tx, using only samples close in 3D and facing the same way
    height, width = M.shape
    y0 = (ty // step) * step
    x0 = (tx // step) * step
    fy = (ty - y0) / step
    fx = (tx - x0) / step
    acc = numpy.zeros(len(ty))
    wsum = numpy.zeros(len(ty))
    Pt = P[ty, tx]
    Nt = N[ty, tx]
    for dy, dx, w in ((0, 0, (1 - fy) * (1 - fx)), (0, step, (1 - fy) * fx), (step, 0, fy * (1 - fx)), (step, step, fy * fx)):
        cy = y0 + dy
        cx = x0 + dx
        ok = (cy < height) & (cx < width) & (w > 0)
        cy = numpy.minimum(cy, height - 1)
        cx = numpy.minimum(cx, width - 1)
        ok &= M[cy, cx]
        ok &= ((P[cy, cx] - Pt) ** 2).sum(-1) < threshold * threshold
        ok &= (N[cy, cx] * Nt).sum(-1) > 0.5
        acc += w * ok * values[cy, cx]
        wsum += w * ok
    good = wsum > 1e-6
    return numpy.where(good, acc / numpy.maximum(wsum, 1e-12), 0.0), ~good

def get_per_pixel_curvature_values(ed, P, N, M, distance):
    # Curvature for every texel of the position P and normal N maps, mid grey
    # where flat. Returns None if no texel is covered
    height, width = M.shape
    both = M[:, 1:] & M[:, :-1]
    if not both.any(): return None
    texel = float(numpy.median(numpy.linalg.norm(P[:, 1:] - P[:, :-1], axis=-1)[both]))
    sigma0 = 3 * texel
    weights = get_curvature_level_weights(ed, sigma0, distance)

    # The narrowest width draws the crisp lines so it is measured at every
    # texel, wider ones are smooth enough to measure on a coarser grid
    max_step = max(1, 8 * max(height, width) // 1024)
    signal = numpy.zeros((height, width))
    yy, xx = numpy.nonzero(M)
    grids = {}
    for level in sorted(weights):
        sigma = sigma0 * 2.0 ** level
        step = int(min(2 ** level, max_step))
        if step == 1:
            signal[yy, xx] += measure_curvature_edges(P[yy, xx], N[yy, xx], ed, weights[level], sigma)
            continue
        if step not in grids:
            gm = M.copy()
            gm[numpy.arange(height) % step != 0, :] = False
            gm[:, numpy.arange(width) % step != 0] = False
            gy, gx = numpy.nonzero(gm)
            grids[step] = {'values': numpy.zeros((height, width)), 'levels': [], 'gy': gy, 'gx': gx}
        g = grids[step]
        g['values'][g['gy'], g['gx']] += measure_curvature_edges(P[g['gy'], g['gx']], N[g['gy'], g['gx']], ed, weights[level], sigma)
        g['levels'].append(level)

    # Interpolate each grid onto the next finer one, then the finest onto
    # every texel. Texels without a usable sample are measured directly
    def carry(g, step, ty, tx):
        threshold = 0.75 * sigma0 * 2.0 ** min(g['levels'])
        res, miss = interpolate_curvature_grid(g['values'], step, P, N, M, threshold, ty, tx)
        if miss.any():
            my, mx = ty[miss], tx[miss]
            for level in g['levels']:
                res[miss] += measure_curvature_edges(P[my, mx], N[my, mx], ed, weights[level], sigma0 * 2.0 ** level)
        return res

    steps = sorted(grids, reverse=True)
    for a, b in zip(steps[:-1], steps[1:]):
        ga, gb = grids[a], grids[b]
        gb['values'][gb['gy'], gb['gx']] += carry(ga, a, gb['gy'], gb['gx'])
        gb['levels'] = gb['levels'] + ga['levels']
    if steps:
        signal[yy, xx] += carry(grids[steps[-1]], steps[-1], yy, xx)

    # Soft saturation, then stretch symmetrically so flat stays mid grey
    signal = numpy.tanh(signal)
    peak = numpy.abs(signal[M]).max()
    if peak > 1e-5: signal /= peak
    return numpy.where(M, 0.5 + 0.5 * signal, 0.5)

def get_world_mesh_arrays(objs):
    # Mesh data of every object in world space, so they share one measure
    arrays = [[] for i in range(8)]
    nv = ne = nl = 0
    for ob in objs:
        me = ob.data
        if len(me.vertices) == 0 or len(me.polygons) == 0: continue

        co, ls, lt, ev, le, lv, cn = get_mesh_corner_arrays(me)
        mw = numpy.array(ob.matrix_world, dtype=numpy.float64)
        co = co.astype(numpy.float64) @ mw[:3, :3].T + mw[:3, 3]
        cn = cn.astype(numpy.float64) @ numpy.linalg.inv(mw[:3, :3])
        cn /= numpy.maximum(numpy.linalg.norm(cn, axis=1), 1e-12)[:, None]
        scale = numpy.full(len(ls), abs(numpy.linalg.det(mw[:3, :3])) ** (1.0 / 3.0))

        for a, x in zip(arrays, (co, ls + nl, lt, ev + nv, le + ne, lv + nv, cn, scale)): a.append(x)
        nv += len(co); ne += len(ev); nl += len(lv)

    if nv == 0: return None
    return [numpy.concatenate(a) for a in arrays]

def get_per_pixel_curvature_image(mat, tex, bsdf, objs, distance, width, height):
    # Bake the world position and true normal behind every texel, with one
    # sample and no margin so uncovered texels stay empty, then measure the
    # curvature of the mesh edges around each of them
    scene = bpy.context.scene
    image = bpy.data.images.new(TEMP_CURV_IMAGE, width=width, height=height, alpha=True, float_buffer=True)
    image.colorspace_settings.name = get_noncolor_name()
    tex.image = image
    mat.node_tree.nodes.active = tex

    ori_samples = scene.cycles.samples
    ori_margin = get_scene_bake_margin(scene)
    scene.cycles.samples = 1
    set_scene_bake_margin(scene, 0)

    geometry = mat.node_tree.nodes.new('ShaderNodeNewGeometry')
    maps = []
    for name in ('Position', 'True Normal'):
        mat.node_tree.links.new(geometry.outputs[name], bsdf.inputs[0])
        bake_object_op()
        pxs = numpy.empty(width * height * 4, dtype=numpy.float32)
        image.pixels.foreach_get(pxs)
        maps.append(pxs.reshape(height, width, 4)[:, :, :3].astype(numpy.float64))
    simple_remove_node(mat.node_tree, geometry)

    scene.cycles.samples = ori_samples
    set_scene_bake_margin(scene, ori_margin)

    positions, normals = maps
    nlen = numpy.linalg.norm(normals, axis=-1)
    covered = nlen > 0.5
    normals /= numpy.maximum(nlen, 1e-9)[:, :, None]

    arrays = get_world_mesh_arrays(objs)
    values = None
    if arrays:
        edge_data = get_curvature_edge_data(*arrays)
        values = get_per_pixel_curvature_values(edge_data, positions, normals, covered, distance)

    if values is None:
        remove_datablock(bpy.data.images, image)
        return None

    pxs = numpy.ones((height, width, 4), dtype=numpy.float32)
    pxs[:, :, :3] = values[:, :, None]
    image.pixels.foreach_set(pxs.ravel())
    image.update()

    return image

def normalize_image_values(image):
    pxs = numpy.empty(shape=image.size[0] * image.size[1] * 4, dtype=numpy.float32)
    image.pixels.foreach_get(pxs)

    pxs.shape = (-1, 4)
    min_val = pxs[:, :3].min()
    max_val = pxs[:, :3].max()

    if max_val - min_val > 0.00001:
        pxs[:, :3] = (pxs[:, :3] - min_val) / (max_val - min_val)
        image.pixels.foreach_set(pxs.ravel())
        image.update()

def get_image_minmax_value(image):
    
    if is_bl_newer_than(2, 83):
        pxs = numpy.empty(shape=image.size[0] * image.size[1] * 4, dtype=numpy.float32)
        image.pixels.foreach_get(pxs)

        pxs.shape = (-1, image.size[0], 4)

        # Set alpha to half
        pxs *= (1, 1, 1, 0.5)

        min_val = pxs.min()
        max_val = pxs.max()

        return min_val, max_val
    else:
        # TODO: Get minimum and maximum pixel on legacy blenders
        return 0.4, 0.6

def bake_object_op(bake_type='EMIT'):
    try:
        if bake_type != 'EMIT':
            bpy.ops.object.bake(type=bake_type)
        else: bpy.ops.object.bake()
    except Exception as e:
        scene = bpy.context.scene
        if scene.cycles.device == 'GPU':
            print('EXCEPTIION: GPU baking failed! Trying to use CPU...')
            scene.cycles.device = 'CPU'

            if bake_type != 'EMIT':
                bpy.ops.object.bake(type=bake_type)
            else: bpy.ops.object.bake()
        else:
            print('EXCEPTIION:', e)

def remember_before_bake(yp=None, mat=None):
    book = {}
    book['scene'] = scene = bpy.context.scene
    book['obj'] = obj = bpy.context.object
    book['mode'] = obj.mode
    uv_layers = get_uv_layers(obj)
    ypui = bpy.context.window_manager.ypui

    # Remember render settings
    book['ori_engine'] = scene.render.engine
    book['ori_bake_type'] = scene.cycles.bake_type
    book['ori_samples'] = scene.cycles.samples
    book['ori_use_osl'] = scene.cycles.shading_system
    book['ori_threads_mode'] = scene.render.threads_mode
    book['ori_margin'] = scene.render.bake.margin
    book['ori_use_clear'] = scene.render.bake.use_clear
    book['ori_normal_space'] = scene.render.bake.normal_space
    book['ori_simplify'] = scene.render.use_simplify
    book['ori_device'] = scene.cycles.device
    book['ori_use_motion_blur'] = scene.render.use_motion_blur
    if hasattr(scene.render.bake, 'use_pass_direct'): book['ori_use_pass_direct'] = scene.render.bake.use_pass_direct
    if hasattr(scene.render.bake, 'use_pass_indirect'): book['ori_use_pass_indirect'] = scene.render.bake.use_pass_indirect
    if hasattr(scene.render.bake, 'use_pass_diffuse'): book['ori_use_pass_diffuse'] = scene.render.bake.use_pass_diffuse
    if hasattr(scene.render.bake, 'use_pass_emit'): book['ori_use_pass_emit'] = scene.render.bake.use_pass_emit
    if hasattr(scene.render.bake, 'use_pass_ambient_occlusion'):
        book['ori_use_pass_ambient_occlusion'] = scene.render.bake.use_pass_ambient_occlusion

    if hasattr(scene.render, 'tile_x'):
        book['ori_tile_x'] = scene.render.tile_x
        book['ori_tile_y'] = scene.render.tile_y
    book['ori_use_selected_to_active'] = scene.render.bake.use_selected_to_active
    if hasattr(scene.render.bake, 'max_ray_distance'):
        book['ori_max_ray_distance'] = scene.render.bake.max_ray_distance
    book['ori_cage_extrusion'] = scene.render.bake.cage_extrusion
    book['ori_use_cage'] = scene.render.bake.use_cage
    if is_bl_newer_than(2, 80):
        book['ori_cage_object_name'] = scene.render.bake.cage_object.name if scene.render.bake.cage_object else ''
    else: book['ori_cage_object_name'] = scene.render.bake.cage_object

    if hasattr(scene.render.bake, 'margin_type'):
        book['ori_margin_type'] = scene.render.bake.margin_type

    if hasattr(scene.cycles, 'use_denoising'):
        book['ori_use_denoising'] = scene.cycles.use_denoising

    if hasattr(scene.cycles, 'use_fast_gi'):
        book['ori_use_fast_gi'] = scene.cycles.use_fast_gi

    if hasattr(scene.render.bake, 'target'):
        book['ori_bake_target'] = scene.render.bake.target

    if is_bl_newer_than(2, 80):
        book['ori_material_override'] = bpy.context.view_layer.material_override
    else: book['ori_material_override'] = scene.render.layers.active.material_override

    # Multires related
    book['ori_use_bake_multires'] = get_scene_bake_multires(scene)
    book['ori_use_bake_clear'] = get_scene_bake_clear(scene)
    book['ori_render_bake_type'] = get_scene_render_bake_type(scene)
    book['ori_bake_margin'] = get_scene_bake_margin(scene)

    if is_bl_newer_than(2, 81) and not is_bl_newer_than(3) and scene.cycles.device == 'GPU' and 'compute_device_type' in bpy.context.preferences.addons['cycles'].preferences:
        book['compute_device_type'] = bpy.context.preferences.addons['cycles'].preferences['compute_device_type']

    # Remember uv
    book['ori_active_uv'] = uv_layers.active.name
    active_render_uvs = [u for u in uv_layers if u.active_render]
    if active_render_uvs:
        book['ori_active_render_uv'] = active_render_uvs[0].name

    # Remember if 3d viewport is in local view
    space = bpy.context.space_data
    if space.type == 'VIEW_3D':
        book['ori_space_local_view'] = space.local_view
        book['ori_space_view_matrix'] = space.region_3d.view_matrix.copy()

    # Remember scene objects
    if is_bl_newer_than(2, 80):
        book['ori_hide_selects'] = [o for o in bpy.context.view_layer.objects if o.hide_select]
        book['ori_active_selected_objs'] = [o for o in bpy.context.view_layer.objects if o.select_get()]
        book['ori_hide_renders'] = [o for o in bpy.context.view_layer.objects if o.hide_render]
        book['ori_hide_viewports'] = [o for o in bpy.context.view_layer.objects if o.hide_viewport]
        book['ori_hide_objs'] = [o for o in bpy.context.view_layer.objects if o.hide_get()]

        layer_cols = get_all_layer_collections([], bpy.context.view_layer.layer_collection)

        book['ori_layer_col_hide_viewport'] = [lc for lc in layer_cols if lc.hide_viewport]
        book['ori_layer_col_exclude'] = [lc for lc in layer_cols if lc.exclude]
        book['ori_col_hide_viewport'] = [c for c in bpy.data.collections if c.hide_viewport]
        book['ori_col_hide_render'] = [c for c in bpy.data.collections if c.hide_render]

        # Remember space data
        if space.type == 'VIEW_3D':
            book['ori_space_show_object_viewport_mesh'] = space.show_object_viewport_mesh
            book['ori_space_show_object_select_mesh'] = space.show_object_select_mesh

    else: 
        book['ori_hide_selects'] = [o for o in scene.objects if o.hide_select]
        book['ori_active_selected_objs'] = [o for o in scene.objects if o.select]
        book['ori_hide_renders'] = [o for o in scene.objects if o.hide_render]
        book['ori_hide_objs'] = [o for o in scene.objects if o.hide]
        book['ori_scene_layers'] = [i for i in range(20) if scene.layers[i]]

    # Remember image editor images
    book['editor_images'] = [a.spaces[0].image for a in bpy.context.screen.areas if a.type == 'IMAGE_EDITOR']
    book['editor_pins'] = [a.spaces[0].use_image_pin for a in bpy.context.screen.areas if a.type == 'IMAGE_EDITOR']

    # Remember world settings
    if scene.world:
        book['ori_world_name'] = scene.world.name
        book['ori_distance'] = scene.world.light_settings.distance

    # Remember ypui
    #book['ori_disable_temp_uv'] = ypui.disable_auto_temp_uv_update

    # Remember yp
    if yp:
        book['parallax_ch'] = get_root_parallax_channel(yp)
    else: book['parallax_ch'] = None

    # Remember material props
    if mat:
        book['ori_bsdf'] = mat.yp.ori_bsdf

    return book

def get_active_render_uv_node(tree, active_render_uv_name):
    act_uv = tree.nodes.get(ACTIVE_UV_NODE)
    if not act_uv:
        act_uv = tree.nodes.new('ShaderNodeUVMap')
        act_uv.name = ACTIVE_UV_NODE
        act_uv.uv_map = active_render_uv_name

    return act_uv

def add_active_render_uv_node(tree, active_render_uv_name):
    for n in tree.nodes:
        # Check for vector input
        if n.bl_idname.startswith('ShaderNodeTex'):
            vec = n.inputs.get('Vector')
            if vec and len(vec.links) == 0:
                act_uv = get_active_render_uv_node(tree, active_render_uv_name)
                tree.links.new(act_uv.outputs[0], vec)

        # Check for texcoord node
        if n.type == 'TEX_COORD':
            for l in n.outputs['UV'].links:
                act_uv = get_active_render_uv_node(tree, active_render_uv_name)
                tree.links.new(act_uv.outputs[0], l.to_socket)

        # Check for normal map
        if n.type == 'NORMAL_MAP':
            n.uv_map = active_render_uv_name

        if n.type == 'GROUP' and n.node_tree and not n.node_tree.yp.is_ypaint_node:
            add_active_render_uv_node(n.node_tree, active_render_uv_name)

def realize_particle_instances(objs):

    space = bpy.context.space_data

    # Remember active object
    ori_active_object = bpy.context.object

    # Make sure it's in global view
    ori_local_view = False
    ori_view_matrix = None
    if space.type == 'VIEW_3D' and space.local_view:
        ori_local_view = True
        ori_view_matrix = space.region_3d.view_matrix.copy()

        try: bpy.ops.view3d.localview()
        except: pass

    realized_objs = []

    # Check for particles
    for obj in objs:
        instance_found = False
        for ps in obj.particle_systems:
            if ps.settings.render_type in {'OBJECT', 'COLLECTION'}:
                instance_found = True
                break

        if instance_found:

            # Select object
            if is_bl_newer_than(2, 80):
                obj.hide_viewport = False
            set_object_hide(obj, False)
            set_object_select(obj, True)
            set_active_object(obj)

            # Need to check current scene objects since they're will be compared to get realized objects
            cur_objs = [o for o in get_scene_objects()]

            # NOTE: HACK: Move object sometimes needed before realizing the instance
            bpy.ops.transform.translate()

            # Make hair instance real
            try: bpy.ops.object.duplicates_make_real()
            except: print('EXCEPTION: Particles in object "'+obj.name+'" cannot be realized!')

            # Get realized particle objects
            realized_objs.extend([o for o in get_scene_objects() if o not in cur_objs])

    # Recover active object
    if bpy.context.object != ori_active_object:
        set_active_object(ori_active_object)

    # Recover local view
    if ori_local_view:
        try: bpy.ops.view3d.localview()
        except: pass
        space.region_3d.view_matrix = ori_view_matrix

    return realized_objs

def prepare_other_objs_colors(yp, other_objs):

    other_mats = []
    other_sockets = []
    other_defaults = []
    other_alpha_sockets = []
    other_alpha_defaults = []

    ori_mat_no_nodes = []

    valid_bsdf_types = ['BSDF_PRINCIPLED', 'BSDF_DIFFUSE', 'EMISSION']

    # Realize particle instances
    other_temp_objs = realize_particle_instances(other_objs)
    other_objs.extend(other_temp_objs)

    for o in other_objs:
        # Set new material if there's no material
        if len(o.data.materials) == 0:
            temp_mat = get_temp_default_material()
            o.data.materials.append(temp_mat)
        else:
            for i, m in enumerate(o.data.materials):
                if m == None:
                    temp_mat = get_temp_default_material()
                    o.data.materials[i] = temp_mat
                elif not is_mat_use_nodes(m):
                    if m not in ori_mat_no_nodes:
                        ori_mat_no_nodes.append(m)
                    if hasattr(m, 'use_nodes'): m.use_nodes = True

        for mat in o.data.materials:
            if mat == None: continue
            if mat in other_mats: continue
            if not is_mat_use_nodes(mat): continue

            # Get material output
            output = get_material_output(mat)
            if not output: continue

            socket = None
            default = None
            alpha_socket = None
            alpha_default = 1.0

            if mat in ori_mat_no_nodes and hasattr(mat, 'diffuse_color'):
                default = mat.diffuse_color

            # Check for possible sockets available on the bsdf node
            if not socket:
                # Search for main bsdf
                bsdf_node = get_closest_bsdf_backward(output, valid_bsdf_types, include_any=True)

                if bsdf_node:
                    if bsdf_node.type not in valid_bsdf_types:
                        # Get non bsdf input
                        for outp in bsdf_node.outputs:
                            if not outp.enabled: continue
                            for link in outp.links:
                                if link.to_socket == output.inputs[0]:
                                    socket = link.from_socket
                    else:

                        if bsdf_node.type == 'BSDF_PRINCIPLED':
                            socket = bsdf_node.inputs['Base Color']

                        elif 'Color' in bsdf_node.inputs:
                            socket = bsdf_node.inputs['Color']

                        if socket:
                            if len(socket.links) == 0:
                                if default == None:
                                    default = socket.default_value
                            else:
                                socket = socket.links[0].from_socket

                        # Get alpha socket
                        alpha_socket = bsdf_node.inputs.get('Alpha')
                        if alpha_socket:

                            if len(alpha_socket.links) == 0:
                                alpha_default = alpha_socket.default_value
                                alpha_socket = None
                            else:
                                alpha_socket = alpha_socket.links[0].from_socket

            # Append objects and materials if socket is found
            if socket or default:
                other_mats.append(mat)
                other_sockets.append(socket)
                other_defaults.append(default)
                other_alpha_sockets.append(alpha_socket)
                other_alpha_defaults.append(alpha_default)

    return other_mats, other_sockets, other_defaults, other_alpha_sockets, other_alpha_defaults, ori_mat_no_nodes, other_temp_objs

def prepare_other_objs_channels(yp, other_objs):
    ch_other_objects = []
    ch_other_mats = []
    ch_other_sockets = []
    ch_other_defaults = []
    ch_other_default_weights = []
    ch_other_alpha_sockets = []
    ch_other_alpha_defaults = []

    ori_mat_no_nodes = []

    # Realize particle instances
    other_temp_objs = realize_particle_instances(other_objs)
    other_objs.extend(other_temp_objs)

    valid_bsdf_types = ['BSDF_PRINCIPLED', 'BSDF_DIFFUSE', 'EMISSION']

    for ch in yp.channels:
        objs = []
        mats = []
        sockets = []
        defaults = []
        default_weights = []
        alpha_sockets = []
        alpha_defaults = []

        for o in other_objs:

            # Normal channel will always use any objects
            if ch.special_type == 'NORMAL':
                objs.append(o)
                continue

            # Set new material if there's no material
            if len(o.data.materials) == 0:
                temp_mat = get_temp_default_material()
                o.data.materials.append(temp_mat)
            else:
                for i, m in enumerate(o.data.materials):
                    if m == None:
                        temp_mat = get_temp_default_material()
                        o.data.materials[i] = temp_mat
                    elif not is_mat_use_nodes(m):
                        if m not in ori_mat_no_nodes:
                            ori_mat_no_nodes.append(m)
                        if hasattr(m, 'use_nodes'): m.use_nodes = True

            for mat in o.data.materials:
                if mat == None: continue
                #if mat in mats: continue
                if not is_mat_use_nodes(mat): continue

                # Get material output
                output = get_material_output(mat)
                if not output: continue

                socket = None
                default = None
                default_weight = 1.0
                alpha_socket = None
                alpha_default = 1.0

                # If material originally aren't using nodes
                if mat in ori_mat_no_nodes:
                    if ch.name == 'Color' and hasattr(mat, 'diffuse_color'):
                        default = mat.diffuse_color
                    elif hasattr(mat, ch.name):
                        default = getattr(mat, ch.name)
                    elif hasattr(mat, ch.name.lower()):
                        default = getattr(mat, ch.name.lower())

                # Search material nodes for yp node
                yp_node = get_closest_yp_node_backward(output)
                if yp_node:
                    oyp = yp_node.node_tree.yp
                    if ch.name in oyp.channels:
                        socket = yp_node.outputs.get(ch.name)

                    # Check for alpha channel
                    for och in oyp.channels:
                        if och.enable_alpha:
                            alpha_socket = yp_node.outputs.get(och.name + io_suffix['ALPHA'])
                        elif och.special_type == 'ALPHA':
                            alpha_socket = yp_node.outputs.get(och.name)

                # Check for possible sockets available on the bsdf node
                if not socket:
                    # Color channel can take any node, not only bsdf
                    include_any_node = ch.name == 'Color'

                    # Search for main bsdf
                    bsdf_node = get_closest_bsdf_backward(output, valid_bsdf_types, include_any=include_any_node)

                    if bsdf_node:

                        if bsdf_node.type not in valid_bsdf_types:
                            # Get non bsdf input
                            for outp in bsdf_node.outputs:
                                if not outp.enabled: continue
                                for link in outp.links:
                                    if link.to_socket == output.inputs[0]:
                                        socket = link.from_socket
                        else:

                            if ch.name == 'Color' and bsdf_node.type == 'BSDF_PRINCIPLED':
                                socket = bsdf_node.inputs['Base Color']

                            elif ch.name in bsdf_node.inputs:
                                socket = bsdf_node.inputs[ch.name]

                            if socket:
                                if len(socket.links) == 0:
                                    if default == None:
                                        default = socket.default_value

                                        # Blender 4.0 has weight/strength value for some inputs
                                        if is_bl_newer_than(4):
                                            input_prefixes = ['Subsurface', 'Coat', 'Sheen', 'Emission']
                                            for prefix in input_prefixes:
                                                if socket.name.startswith(prefix):

                                                    if socket.name.startswith('Emission'):
                                                        weight_socket_name = 'Emission Strength'
                                                    else: weight_socket_name = prefix + ' Weight'

                                                    # NOTE: Only set the default weight if there's no dedicated channel for weight in destination yp
                                                    if weight_socket_name not in yp.channels and weight_socket_name != socket.name:
                                                        weight_socket = bsdf_node.inputs.get(weight_socket_name)
                                                        if weight_socket:
                                                            default_weight = weight_socket.default_value
                                else:
                                    socket = socket.links[0].from_socket

                            # Get alpha socket
                            alpha_socket = bsdf_node.inputs.get('Alpha')
                            if alpha_socket:

                                if len(alpha_socket.links) == 0:
                                    alpha_default = alpha_socket.default_value
                                    alpha_socket = None
                                else:
                                    alpha_socket = alpha_socket.links[0].from_socket

                # Append objects and materials if socket is found
                if socket or default:
                    mats.append(mat)
                    sockets.append(socket)
                    defaults.append(default)
                    default_weights.append(default_weight)
                    alpha_sockets.append(alpha_socket)
                    alpha_defaults.append(alpha_default)

                    if o not in objs:
                        objs.append(o)

        ch_other_objects.append(objs)
        ch_other_mats.append(mats)
        ch_other_sockets.append(sockets)
        ch_other_defaults.append(defaults)
        ch_other_default_weights.append(default_weights)
        ch_other_alpha_sockets.append(alpha_sockets)
        ch_other_alpha_defaults.append(alpha_defaults)

    return ch_other_objects, ch_other_mats, ch_other_sockets, ch_other_defaults, ch_other_default_weights, ch_other_alpha_sockets, ch_other_alpha_defaults, ori_mat_no_nodes, other_temp_objs

def recover_other_objs_channels(other_objs, ori_mat_no_nodes):
    for o in other_objs:
        if len(o.data.materials) == 1 and o.data.materials[0].name == TEMP_MATERIAL:
            o.data.materials.clear()
        else:
            for i, m in reversed(list(enumerate(o.data.materials))):
                if m.name == TEMP_MATERIAL:
                    o.data.materials.pop(index=i)

    for m in ori_mat_no_nodes:
        if hasattr(m, 'use_nodes'): m.use_nodes = False

    remove_temp_default_material()

def prepare_bake_settings(
        book, objs, yp=None, samples=1, margin=5, uv_map='', bake_type='EMIT', 
        disable_problematic_modifiers=False, hide_other_objs=True, bake_from_multires=False, 
        tile_x=64, tile_y=64, use_selected_to_active=False, max_ray_distance=0.0, cage_extrusion=0.0,
        bake_target = 'IMAGE_TEXTURES',
        source_objs=[], bake_device='CPU', use_denoising=False, margin_type='ADJACENT_FACES', 
        use_cage=False, cage_object_name='', 
        normal_space='TANGENT', use_osl=False,
        unlink_world=True
    ):

    scene = bpy.context.scene
    ypui = bpy.context.window_manager.ypui
    wmyp = bpy.context.window_manager.ypprops

    scene.render.engine = 'CYCLES'
    scene.cycles.samples = samples
    scene.cycles.shading_system = use_osl
    scene.render.threads_mode = 'AUTO'
    scene.render.bake.margin = margin
    #scene.render.bake.use_clear = True
    scene.render.bake.use_clear = False
    scene.render.bake.use_selected_to_active = use_selected_to_active
    if hasattr(scene.render.bake, 'max_ray_distance'):
        scene.render.bake.max_ray_distance = max_ray_distance
    scene.render.bake.cage_extrusion = cage_extrusion
    cage_object = bpy.data.objects.get(cage_object_name) if cage_object_name != '' else None
    #scene.render.bake.use_cage = True if cage_object else False
    scene.render.bake.use_cage = use_cage
    scene.render.use_motion_blur = False
    if cage_object: 
        if is_bl_newer_than(2, 80): scene.render.bake.cage_object = cage_object
        else: scene.render.bake.cage_object = cage_object.name
    scene.render.use_simplify = False
    if hasattr(scene.render.bake, 'use_pass_direct'): scene.render.bake.use_pass_direct = True
    if hasattr(scene.render.bake, 'use_pass_indirect'): scene.render.bake.use_pass_indirect = True
    if hasattr(scene.render.bake, 'use_pass_diffuse'): scene.render.bake.use_pass_diffuse = True
    if hasattr(scene.render.bake, 'use_pass_emit'): scene.render.bake.use_pass_emit = True
    if hasattr(scene.render.bake, 'use_pass_ambient_occlusion'): scene.render.bake.use_pass_ambient_occlusion = True

    if hasattr(scene.render, 'tile_x'):
        scene.render.tile_x = tile_x
        scene.render.tile_y = tile_y

    if hasattr(scene.cycles, 'use_denoising'):
        scene.cycles.use_denoising = use_denoising

    if hasattr(scene.render.bake, 'target'):
        scene.render.bake.target = bake_target

    if hasattr(scene.render.bake, 'margin_type'):
        scene.render.bake.margin_type = margin_type

    if is_bl_newer_than(2, 80):
        bpy.context.view_layer.material_override = None
    else: scene.render.layers.active.material_override = None

    if bake_from_multires:
        set_scene_bake_multires(scene, True)
        set_scene_render_bake_type(scene, bake_type)
        set_scene_bake_margin(scene, margin)
        set_scene_bake_clear(scene, False)
    else: 
        set_scene_bake_multires(scene, False)
        scene.cycles.bake_type = bake_type

    # Old blender will always use CPU
    if not is_bl_newer_than(2, 80) or use_osl:
        scene.cycles.device = 'CPU'
    else: scene.cycles.device = bake_device

    # Use CUDA bake if Optix is selected
    if (is_bl_newer_than(2, 81) and not is_bl_newer_than(3) and 'compute_device_type' in bpy.context.preferences.addons['cycles'].preferences and
            bpy.context.preferences.addons['cycles'].preferences['compute_device_type'] == 3):
        #scene.cycles.device = 'CPU'
        bpy.context.preferences.addons['cycles'].preferences['compute_device_type'] = 1

    if bake_type == 'NORMAL':
        scene.render.bake.normal_space = normal_space

    # Disable other object selections and select only active object
    if is_bl_newer_than(2, 80):

        # Disable exclude only works on source objects
        for o in source_objs:
            layer_cols = get_object_parent_layer_collections([], bpy.context.view_layer.layer_collection, o)
            for lc in layer_cols:
                lc.exclude = False

        # Show viewport and render of object layer collection
        for o in objs:
            o.hide_select = False
            o.hide_viewport = False
            o.hide_render = False
            layer_cols = get_object_parent_layer_collections([], bpy.context.view_layer.layer_collection, o)
            for lc in layer_cols:
                lc.hide_viewport = False
                lc.collection.hide_viewport = False
                lc.collection.hide_render = False

        if hide_other_objs:
            for o in bpy.context.view_layer.objects:
                if o not in objs:
                    o.hide_render = True

        #for o in scene.objects:
        for o in bpy.context.view_layer.objects:
            o.select_set(False)

        for obj in objs:
            obj.hide_set(False)

            if bake_from_multires:
                # Do not select object without multires modifier
                mod = get_multires_modifier(obj)
                if not mod:
                    obj.select_set(False)
                else: obj.select_set(True)
            else:
                obj.select_set(True)
            #print(obj.name, obj.hide_render, obj.select_get())

        # Disable material override
        book['material_override'] = bpy.context.view_layer.material_override
        bpy.context.view_layer.material_override = None

    else:

        for obj in objs:
            obj.hide_select = False
            obj.hide_render = False

        if hide_other_objs:
            for o in scene.objects:
                if o not in objs:
                    o.hide_render = True

        for o in scene.objects:
            o.select = False

        for obj in objs:
            obj.hide = False
            obj.select = True

            # Unhide layer objects
            if not in_active_279_layer(obj):
                for i in range(20):
                    if obj.layers[i] and not scene.layers[i]:
                        scene.layers[i] = True
                        break

            # Blender 2.76 needs all objects to be UV unwrapped
            if not is_bl_newer_than(2, 77):
                ori_active_object = scene.objects.active
                uv_layers = get_uv_layers(obj)
                if len(uv_layers) == 0:
                    scene.objects.active = obj
                    bpy.ops.wm.y_add_simple_uvs()
                if scene.objects.active != ori_active_object:
                    scene.objects.active = ori_active_object

    book['obj_mods_lib'] = {}
    if disable_problematic_modifiers:
        for obj in objs:
            book['obj_mods_lib'][obj.name] = {}
            book['obj_mods_lib'][obj.name]['disabled_mods'] = []
            book['obj_mods_lib'][obj.name]['disabled_viewport_mods'] = []

            for mod in get_problematic_modifiers(obj):

                if mod.show_render:
                    mod.show_render = False
                    book['obj_mods_lib'][obj.name]['disabled_mods'].append(mod.name)

                if mod.show_viewport:
                    mod.show_viewport = False
                    book['obj_mods_lib'][obj.name]['disabled_viewport_mods'].append(mod.name)

    space = bpy.context.space_data

    if space.type == 'VIEW_3D':
        # Make sure mesh objects are visible
        if is_bl_newer_than(2, 80):
            space.show_object_viewport_mesh = True
            space.show_object_select_mesh = True

        # Use global view
        if space.local_view:
            try: bpy.ops.view3d.localview()
            except: pass

    # Disable auto temp uv update
    #ypui.disable_auto_temp_uv_update = True

    # Set to object mode
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        try: bpy.ops.object.mode_set(mode = 'OBJECT')
        except: pass

    # Disable parallax channel
    if book['parallax_ch']:
        book['parallax_ch'].enable_parallax = False

    # Remember object materials related to baking
    book['ori_mat_objs'] = []
    book['ori_mat_objs_active_nodes'] = []

    for o in objs:
        mat = o.active_material
        if not mat: continue

        # Remember other material active nodes
        active_node_names = []
        for m in o.data.materials:
            if m and is_mat_use_nodes(m) and m.node_tree.nodes.active:
                active_node_names.append(m.node_tree.nodes.active.name)
                continue
            active_node_names.append('')

        book['ori_mat_objs'].append(o.name)
        book['ori_mat_objs_active_nodes'].append(active_node_names)

        # Add extra uv nodes for non connected texture nodes outside yp node
        if uv_map != '':

            uv_layers = get_uv_layers(o)
            active_render_uvs = [u for u in uv_layers if u.active_render]

            if active_render_uvs:
                active_render_uv = active_render_uvs[0]

                # Only add new uv node if target uv map is different than active render uv
                if active_render_uv.name != uv_map:
                    add_active_render_uv_node(mat.node_tree, active_render_uv.name)

        for m in o.data.materials:
            if not m or not is_mat_use_nodes(m): continue

            # Create temporary image texture node to make sure
            # other materials inside single object did not bake to their active image
            if m != mat:
                temp = m.node_tree.nodes.get(EMPTY_IMG_NODE)
                if not temp:
                    temp = m.node_tree.nodes.new('ShaderNodeTexImage')
                    temp.name = EMPTY_IMG_NODE
                m.node_tree.nodes.active = temp

    # Set active uv layers
    if uv_map != '':
        for obj in objs:
            if obj.type != 'MESH': continue
            #set_active_uv_layer(obj, uv_map)
            uv_layers = get_uv_layers(obj)
            uv = uv_layers.get(uv_map)
            if uv: 
                uv_layers.active = uv
                uv.active_render = True

    # In some scene, world can cause bake to fail, so unlink the world before baking
    if unlink_world:
        scene.world = None

def recover_bake_settings(book, yp=None, recover_active_uv=False, mat=None):
    scene = book['scene']
    obj = book['obj']
    uv_layers = get_uv_layers(obj)
    ypui = bpy.context.window_manager.ypui
    wmyp = bpy.context.window_manager.ypprops

    scene.render.engine = book['ori_engine']
    scene.cycles.samples = book['ori_samples']
    scene.cycles.shading_system = book['ori_use_osl']
    scene.cycles.bake_type = book['ori_bake_type']
    scene.render.threads_mode = book['ori_threads_mode']
    scene.render.bake.margin = book['ori_margin']
    scene.render.bake.use_clear = book['ori_use_clear']
    scene.render.bake.normal_space = book['ori_normal_space']
    scene.render.use_simplify = book['ori_simplify']
    scene.render.use_motion_blur = book['ori_use_motion_blur']
    scene.cycles.device = book['ori_device']
    if hasattr(scene.render.bake, 'use_pass_direct'): scene.render.bake.use_pass_direct = book['ori_use_pass_direct']
    if hasattr(scene.render.bake, 'use_pass_indirect'): scene.render.bake.use_pass_indirect = book['ori_use_pass_indirect']
    if hasattr(scene.render.bake, 'use_pass_emit'): scene.render.bake.use_pass_emit = book['ori_use_pass_emit']
    if hasattr(scene.render.bake, 'use_pass_diffuse'): scene.render.bake.use_pass_diffuse = book['ori_use_pass_diffuse']
    if hasattr(scene.render.bake, 'use_pass_ambient_occlusion'): scene.render.bake.use_pass_ambient_occlusion = book['ori_use_pass_ambient_occlusion']
    if hasattr(scene.render, 'tile_x'):
        scene.render.tile_x = book['ori_tile_x']
        scene.render.tile_y = book['ori_tile_y']
    if hasattr(scene.cycles, 'use_denoising'):
        scene.cycles.use_denoising = book['ori_use_denoising']
    if hasattr(scene.cycles, 'use_fast_gi'):
        scene.cycles.use_fast_gi = book['ori_use_fast_gi']
    if hasattr(scene.render.bake, 'target'):
        scene.render.bake.target = book['ori_bake_target']
    if hasattr(scene.render.bake, 'margin_type'):
        scene.render.bake.margin_type = book['ori_margin_type']
    scene.render.bake.use_selected_to_active = book['ori_use_selected_to_active']
    if hasattr(scene.render.bake, 'max_ray_distance'):
        scene.render.bake.max_ray_distance = book['ori_max_ray_distance']
    scene.render.bake.cage_extrusion = book['ori_cage_extrusion']
    scene.render.bake.use_cage = book['ori_use_cage']
    if book['ori_cage_object_name'] != '':
        cage_object = bpy.data.objects.get(book['ori_cage_object_name'])
        if cage_object: 
            if is_bl_newer_than(2, 80): scene.render.bake.cage_object = cage_object
            else: scene.render.bake.cage_object = cage_object.name

    if is_bl_newer_than(2, 80):
        bpy.context.view_layer.material_override = book['ori_material_override']
    else: scene.render.layers.active.material_override = book['ori_material_override']

    # Multires related
    set_scene_bake_multires(scene, book['ori_use_bake_multires'])
    set_scene_bake_clear(scene, book['ori_use_bake_clear'])
    set_scene_render_bake_type(scene, book['ori_render_bake_type'])
    set_scene_bake_margin(scene, book['ori_bake_margin'])

    if 'compute_device_type' in book:
        bpy.context.preferences.addons['cycles'].preferences['compute_device_type'] = book['compute_device_type']

    if is_bl_newer_than(2, 80) and 'material_override' in book:
        bpy.context.view_layer.material_override = book['material_override']

    # Recover world
    if 'ori_world_name' in book:
        world = bpy.data.worlds.get(book['ori_world_name'])
        if world and scene.world != world:
            scene.world = world

    # Recover world settings
    if scene.world:
        scene.world.light_settings.distance = book['ori_distance']

    # Recover uv
    if recover_active_uv:
        uvl = uv_layers.get(book['ori_active_uv'])
        if uvl: uv_layers.active = uvl

        # NOTE: Blender 2.90 or lower need to use active render so the UV in image editor paint mode is updated
        if not is_bl_newer_than(2, 91):
            if 'ori_active_render_uv' in book:
                uvl = uv_layers.get(book['ori_active_render_uv'])
                if uvl: uvl.active_render = True

    if is_bl_newer_than(2, 91):
        if 'ori_active_render_uv' in book:
            uvl = uv_layers.get(book['ori_active_render_uv'])
            if uvl: uvl.active_render = True

    # Recover active object
    set_active_object(obj)

    # Recover active object mode
    if obj.mode != book['mode']:
        bpy.ops.object.mode_set(mode = book['mode'])

    # Disable other object selections
    if is_bl_newer_than(2, 80):

        # Recover collections
        layer_cols = get_all_layer_collections([], bpy.context.view_layer.layer_collection)
        for lc in layer_cols:
            if lc in book['ori_layer_col_hide_viewport']:
                lc.hide_viewport = True
            else: lc.hide_viewport = False

            if lc in book['ori_layer_col_exclude']:
                lc.exclude = True
            else: lc.exclude = False

        for c in bpy.data.collections:
            if c in book['ori_col_hide_viewport']:
                c.hide_viewport = True
            else: c.hide_viewport = False

            if c in book['ori_col_hide_render']:
                c.hide_render = True
            else: c.hide_render = False

        objs = [o for o in bpy.context.view_layer.objects]
        for o in objs:
            if o in book['ori_active_selected_objs']:
                o.select_set(True)
            else: o.select_set(False)
            if o in book['ori_hide_renders']:
                o.hide_render = True
            else: o.hide_render = False
            if o in book['ori_hide_viewports']:
                o.hide_viewport = True
            else: o.hide_viewport = False
            if o in book['ori_hide_objs']:
                o.hide_set(True)
            else: o.hide_set(False)
            if o in book['ori_hide_selects']:
                o.hide_select = True
            else: o.hide_select = False

        # Recover space data
        space = bpy.context.space_data
        if space.type == 'VIEW_3D':
            space.show_object_viewport_mesh = book['ori_space_show_object_viewport_mesh']
            space.show_object_select_mesh = book['ori_space_show_object_select_mesh']

    else:
        for o in scene.objects:
            if o in book['ori_active_selected_objs']:
                o.select = True
            else: o.select = False
            if o in book['ori_hide_renders']:
                o.hide_render = True
            else: o.hide_render = False
            if o in book['ori_hide_objs']:
                o.hide = True
            else: o.hide = False
            if o in book['ori_hide_selects']:
                o.hide_select = True
            else: o.hide_select = False
        for i in range(20):
            scene.layers[i] = i in book['ori_scene_layers']

    # Recover image editors
    for i, area in enumerate([a for a in bpy.context.screen.areas if a.type == 'IMAGE_EDITOR']):
        # Some image can be deleted after baking process so use try except
        try: area.spaces[0].image = book['editor_images'][i]
        except: area.spaces[0].image = None

        area.spaces[0].use_image_pin = book['editor_pins'][i]

    # Recover local view
    space = bpy.context.space_data
    if space.type == 'VIEW_3D':
        if book['ori_space_local_view'] and not space.local_view:
            try: bpy.ops.view3d.localview()
            except: pass
            if 'ori_space_view_matrix' in book:
                space.region_3d.view_matrix = book['ori_space_view_matrix']

    # Recover ypui
    #ypui.disable_auto_temp_uv_update = book['ori_disable_temp_uv']

    # Recover parallax
    if book['parallax_ch']:
        book['parallax_ch'].enable_parallax = True

    # Recover modifiers
    for obj_name, lib in book['obj_mods_lib'].items():
        o = get_scene_objects().get(obj_name)
        if o:
            for mod_name in lib['disabled_mods']:
                mod = o.modifiers.get(mod_name)
                if mod: mod.show_render = True

            for mod_name in lib['disabled_viewport_mods']:
                mod = o.modifiers.get(mod_name)
                if mod: mod.show_viewport = True

    if mat:
        # Recover stored material original bsdf for preview
        if 'ori_bsdf' in book:
            mat.yp.ori_bsdf = book['ori_bsdf']

    # Recover other material active nodes
    if 'ori_mat_objs' in book:
        for i, o_name in enumerate(book['ori_mat_objs']):
            o = bpy.data.objects.get(o_name)
            if not o: continue
            for j, m in enumerate(o.data.materials):
                if not m or not is_mat_use_nodes(m): continue
                active_node = m.node_tree.nodes.get(book['ori_mat_objs_active_nodes'][i][j])
                m.node_tree.nodes.active = active_node

                # Remove temporary nodes
                temp = m.node_tree.nodes.get(EMPTY_IMG_NODE)
                if temp: m.node_tree.nodes.remove(temp)
                #act_uv = m.node_tree.nodes.get(ACTIVE_UV_NODE)
                #if act_uv: m.node_tree.nodes.remove(act_uv)

def prepare_composite_settings(res_x=1024, res_y=1024, use_hdr=False):
    book = {}

    # Remember original scene
    book['ori_scene_name'] = bpy.context.scene.name

    # Remember active object and view layer
    book['ori_viewlayer'] = bpy.context.window.view_layer.name if is_bl_newer_than(2, 80) and bpy.context.window.view_layer else ''
    book['ori_object'] = bpy.context.object.name if bpy.context.object else ''

    # Check if original viewport is using camera view
    area = bpy.context.area
    book['ori_camera_view'] = area.type == 'VIEW_3D' and area.spaces[0].region_3d.view_perspective == 'CAMERA'

    # Create new temporary scene
    scene = bpy.data.scenes.new(name='TEMP_COMPOSITE_SCENE')
    if is_bl_newer_than(2, 80):
        bpy.context.window.scene = scene
    else: bpy.context.screen.scene = scene

    # Set up render settings
    scene.cycles.samples = 1
    if hasattr(scene, 'eevee'):
        scene.eevee.taa_render_samples = 1
    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y
    scene.render.resolution_percentage = 100
    scene.render.pixel_aspect_x = 1.0
    scene.render.pixel_aspect_y = 1.0
    if is_bl_newer_than(5):
        comp_tree = bpy.data.node_groups.new('TEMP_COMPOSITOR_TREE__', 'CompositorNodeTree')
        scene.compositing_node_group = comp_tree
    else:
        scene.use_nodes = True
    scene.view_settings.view_transform = 'Standard' if is_bl_newer_than(2, 80) else 'Default'
    scene.render.dither_intensity = 0.0

    # Float/HDR image related
    scene.render.image_settings.file_format = 'OPEN_EXR' if use_hdr else 'PNG'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.color_depth = '32' if use_hdr else '8'

    # Remember temp scene name
    book['temp_scene_name'] = scene.name

    # Create temporary camera
    if not scene.camera:
        cam_data = bpy.data.cameras.new('TEMP_CAM')
        cam_obj = bpy.data.objects.new('TEMP_CAM', cam_data)
        link_object(scene, cam_obj)
        scene.camera = cam_obj
        book['temp_camera_name'] = cam_obj.name

    return book

def recover_composite_settings(book):
    scene = bpy.data.scenes.get(book['temp_scene_name'])

    # Remove temporary objects
    if 'temp_camera_name' in book:
        cam_obj = bpy.data.objects.get(book['temp_camera_name'])
        if cam_obj:
            cam = cam_obj.data
            remove_datablock(bpy.data.objects, cam_obj)
            remove_datablock(bpy.data.cameras, cam)

    # Remove compositor node tree
    if is_bl_newer_than(5):
        comp_tree = get_compositor_node_tree(scene)
        remove_datablock(bpy.data.node_groups, comp_tree)

    # Remove temp scene
    remove_datablock(bpy.data.scenes, scene)

    # Go back to original scene
    scene = bpy.data.scenes.get(book['ori_scene_name'])
    if is_bl_newer_than(2, 80):
        bpy.context.window.scene = scene
    else: bpy.context.screen.scene = scene

    # Recover camera view
    if book['ori_camera_view']:
        bpy.context.area.spaces[0].region_3d.view_perspective = 'CAMERA'

    # Recover view layer
    if is_bl_newer_than(2, 80):
        ori_viewlayer = bpy.context.scene.view_layers.get(book['ori_viewlayer'])
        if ori_viewlayer and bpy.context.window.view_layer != ori_viewlayer:
            bpy.context.window.view_layer = ori_viewlayer

    # Recover active object
    ori_object = bpy.data.objects.get(book['ori_object'])
    if ori_object and bpy.context.object != ori_object:
        set_active_object(ori_object)

def blur_image(image, filter_type='GAUSS', size=10):
    T = time.time()
    print('BLUR: Doing Blur pass on', image.name + '...')

    # Preparing settings
    book = prepare_composite_settings(use_hdr=image.is_float)
    scene = bpy.context.scene

    # Set up compositor
    tree = get_compositor_node_tree(scene)
    composite = get_compositor_output_node(tree)
    blur = tree.nodes.new('CompositorNodeBlur')
    if not is_bl_newer_than(5):
        blur.filter_type = filter_type
    else: blur.inputs[2].default_value = blur_type_labels[filter_type]
    if is_bl_newer_than(4, 5):
        blur.inputs['Size'].default_value[0] = size
        blur.inputs['Size'].default_value[1] = size
    else:
        blur.size_x = int(size)
        blur.size_y = int(size)
    image_node = tree.nodes.new('CompositorNodeImage')
    image_node.image = image

    gamma = None
    if image.colorspace_settings.name != get_srgb_name() and not image.is_float:
        nodeid = 'ShaderNodeGamma' if is_bl_newer_than(5) else 'CompositorNodeGamma'
        gamma = tree.nodes.new(nodeid)
        gamma.inputs[1].default_value = 2.2

    rgb = image_node.outputs[0]
    if gamma:
        tree.links.new(rgb, gamma.inputs[0])
        rgb = gamma.outputs[0]
    tree.links.new(rgb, blur.inputs['Image'])
    rgb = blur.outputs[0]
    tree.links.new(rgb, composite.inputs[0])

    if image.source == 'TILED': tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    # Get temporary filepath
    ext = 'exr' if image.is_float else 'png'
    filepath = os.path.join(tempfile.gettempdir(), 'TEST_RENDER__.' + ext)

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # Set render resolution
        scene.render.resolution_x = image.size[0]
        scene.render.resolution_y = image.size[1]

        # Render image!
        bpy.ops.render.render()

        # Save the image
        render_result = next(img for img in bpy.data.images if img.type == "RENDER_RESULT")
        render_result.save_render(filepath)
        temp_image = bpy.data.images.load(filepath)

        # Copy image pixels
        copy_image_pixels(temp_image, image)

        # Remove temp image
        remove_datablock(bpy.data.images, temp_image)
        os.remove(filepath)

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    # Recover settings
    recover_composite_settings(book)

    print('BLUR:', image.name, 'blur pass is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')
    return image

def denoise_image(image):
    if not is_bl_newer_than(2, 81): return image

    T = time.time()
    print('DENOISE: Doing Denoise pass on', image.name + '...')

    # Preparing settings
    book = prepare_composite_settings(use_hdr=image.is_float)
    scene = bpy.context.scene

    # Set up compositor
    tree = get_compositor_node_tree(scene)
    composite = get_compositor_output_node(tree)
    denoise = tree.nodes.new('CompositorNodeDenoise')
    if is_bl_newer_than(5):
        denoise.inputs.get('HDR').default_value = image.is_float
    else: denoise.use_hdr = image.is_float
    image_node = tree.nodes.new('CompositorNodeImage')
    image_node.image = image

    gamma = None
    if image.colorspace_settings.name != get_srgb_name() and not image.is_float:
        nodeid = 'ShaderNodeGamma' if is_bl_newer_than(5) else 'CompositorNodeGamma'
        gamma = tree.nodes.new(nodeid)
        gamma.inputs[1].default_value = 2.2

    rgb = image_node.outputs[0]
    if gamma:
        tree.links.new(rgb, gamma.inputs[0])
        rgb = gamma.outputs[0]
    tree.links.new(rgb, denoise.inputs['Image'])
    rgb = denoise.outputs[0]
    tree.links.new(rgb, composite.inputs[0])

    if image.source == 'TILED':
        tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    # Get temporary filepath
    ext = 'exr' if image.is_float else 'png'
    filepath = os.path.join(tempfile.gettempdir(), 'TEST_RENDER__.' + ext)

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # Set render resolution
        scene.render.resolution_x = image.size[0]
        scene.render.resolution_y = image.size[1]

        # Render image!
        bpy.ops.render.render()

        # Save the image
        render_result = next(img for img in bpy.data.images if img.type == "RENDER_RESULT")
        render_result.save_render(filepath)
        temp_image = bpy.data.images.load(filepath)

        # Copy image pixels
        copy_image_pixels(temp_image, image)

        # Remove temp image
        remove_datablock(bpy.data.images, temp_image)
        os.remove(filepath)

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    # Recover settings
    recover_composite_settings(book)

    print('DENOISE:', image.name, 'denoise pass is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')
    return image

def dither_image(image, dither_intensity=1.0, alpha_aware=True):
    if not image.is_float:
        print('DITHER: Cannot dither image \''+image.name+'\' since it\'s not a float image')
        return

    T = time.time()
    print('DITHER: Doing dithering pass on', image.name + '...')

    # Preparing settings
    book = prepare_composite_settings(use_hdr=image.is_float)
    scene = bpy.context.scene

    # Set render to byte image
    scene.render.image_settings.file_format = 'PNG'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.color_depth = '8'
    scene.render.dither_intensity = dither_intensity

    # Set up compositor
    tree = get_compositor_node_tree(scene)
    composite = get_compositor_output_node(tree)
    image_node = tree.nodes.new('CompositorNodeImage')
    image_node.image = image

    if image.source == 'TILED':
        tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    prefix_filename = 'DITHER_RENDER___'
    temp_images = []
    temp_filepaths = []

    # Render dithered byte images
    for i, tilenum in enumerate(tilenums):

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # Get temporary filepath
        filepath = os.path.join(tempfile.gettempdir(), prefix_filename+str(tilenum)+'.png')
        temp_filepaths.append(filepath)

        # Set render resolution
        scene.render.resolution_x = image.size[0]
        scene.render.resolution_y = image.size[1]

        # Connect image's rgb
        tree.links.new(image_node.outputs[0], composite.inputs[0])

        # Disable alpha is necesarry if image has alpha
        if alpha_aware:
            composite.use_alpha = False

        # Render image!
        bpy.ops.render.render()

        # Save the image
        render_result = next(img for img in bpy.data.images if img.type == "RENDER_RESULT")
        render_result.save_render(filepath)
        temp_image = bpy.data.images.load(filepath)
        temp_images.append(temp_image)

        if alpha_aware:
            composite.use_alpha = True

            # Render alpha image!
            bpy.ops.render.render()

            # Save alpha image
            alpha_filepath = os.path.join(tempfile.gettempdir(), prefix_filename+str(tilenum)+'_ALPHA.png')
            render_result = next(img for img in bpy.data.images if img.type == "RENDER_RESULT")
            render_result.save_render(alpha_filepath)
            alpha_image = bpy.data.images.load(alpha_filepath)

            copy_image_channel_pixels(alpha_image, temp_image, 3, 3)

            # Remove alpha image
            remove_datablock(bpy.data.images, alpha_image)
            os.remove(alpha_filepath)

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    # Convert input image to byte
    image = image_ops.toggle_image_bit_depth(image, no_copy=True, force_srgb=True)

    # Copy images
    for i, tilenum in enumerate(tilenums):

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # Get temporary image
        temp_image = temp_images[i]
        filepath = temp_filepaths[i]

        # Copy image pixels
        copy_image_pixels(temp_image, image)

        # Remove temp image
        remove_datablock(bpy.data.images, temp_image)
        os.remove(filepath)

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    # Recover settings
    recover_composite_settings(book)

    print('DENOISE:', image.name, 'dithering pass is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')
    return image

def noise_blur_image(image, alpha_aware=True, factor=1.0, samples=512, bake_device='CPU'):
    T = time.time()
    print('BLUR: Doing Blur pass on', image.name + '...')
    book = remember_before_bake()

    width = image.size[0]
    height = image.size[1]

    # Set active collection to be root collection
    if is_bl_newer_than(2, 80):
        ori_layer_collection = bpy.context.view_layer.active_layer_collection
        bpy.context.view_layer.active_layer_collection = bpy.context.view_layer.layer_collection

    # Create a plane for baking
    plane_obj = create_plane_object()
    prepare_bake_settings(book, [plane_obj], samples=samples, margin=0, bake_device=bake_device)

    # Create temporary material
    mat = bpy.data.materials.new('__TEMP__')
    if hasattr(mat, 'use_nodes'): mat.use_nodes = True
    plane_obj.active_material = mat

    # Create nodes
    output = get_material_output(mat, create_one=True)
    emi = mat.node_tree.nodes.new('ShaderNodeEmission')

    uv_map = mat.node_tree.nodes.new('ShaderNodeUVMap')
    #uv_map.uv_map = 'UVMap' # Will use active UV instead since every language has different default UV name

    blur = mat.node_tree.nodes.new('ShaderNodeGroup')
    blur.node_tree = get_node_tree_lib(lib.BLUR_VECTOR)
    blur.inputs[0].default_value = factor

    source_tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    target_tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    target_tex.image = image

    # Connect nodes

    mat.node_tree.links.new(uv_map.outputs[0], blur.inputs[1])
    mat.node_tree.links.new(blur.outputs[0], source_tex.inputs[0])

    mat.node_tree.links.new(emi.outputs[0], output.inputs[0])
    mat.node_tree.nodes.active = target_tex

    if image.source == 'TILED':
        tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        width = image.size[0]
        height = image.size[1]

        # Copy image
        image_copy = duplicate_image(image)

        # Set source image
        source_tex.image = image_copy

        # Blender 2.79 need to set these parameter to correct the gamma
        if not is_bl_newer_than(2, 80):
            if image.colorspace_settings.name == get_srgb_name():
                source_tex.color_space = 'COLOR'
            else: source_tex.color_space = 'NONE' 

        # Connect nodes again
        mat.node_tree.links.new(source_tex.outputs[0], emi.inputs[0])
        mat.node_tree.links.new(emi.outputs[0], output.inputs[0])

        print('BLUR: Baking blur on', image.name + '...')
        bake_object_op()

        # Run alpha pass
        if alpha_aware:
            print('BLUR: Running alpha pass to blur result of', image.name + '...')

            # TODO: Bake blur on alpha channel
            pass

            # TODO: Bake straight over on blurred rgb
            straight_over = None

            # TODO: Copy result to main image
            #copy_image_channel_pixels(image_copy, image, 3, 3)

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # Remove temp images
        remove_datablock(bpy.data.images, image_copy, user=source_tex, user_prop='image')

    # Remove temp datas
    print('BLUR: Removing temporary data of blur pass')
    if alpha_aware:
        if straight_over and straight_over.node_tree.users == 1:
            remove_datablock(bpy.data.node_groups, straight_over.node_tree, user=straight_over, user_prop='node_tree')

    if blur.node_tree.users == 1:
        remove_datablock(bpy.data.node_groups, blur.node_tree, user=blur, user_prop='node_tree')

    remove_datablock(bpy.data.materials, mat)
    remove_mesh_obj(plane_obj)

    # Recover settings
    recover_bake_settings(book)

    # Recover original active layer collection
    if is_bl_newer_than(2, 80):
        bpy.context.view_layer.active_layer_collection = ori_layer_collection

    print('BLUR:', image.name, 'blur pass is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')

    return image

def create_plane_object():
    # Create the mesh
    mesh = bpy.data.meshes.new("Plane")
    obj = bpy.data.objects.new("Plane", mesh)
    link_object(bpy.context.scene, obj)
    
    # Define the geometry
    verts = [(-1.0, -1.0, 0.0), (1.0, -1.0, 0.0), (1.0, 1.0, 0.0), (-1.0, 1.0, 0.0)]
    faces = [(0, 1, 2, 3)]
    mesh.from_pydata(verts, [], faces)
    mesh.update()

    # Create new UVmap
    uv_layers = get_uv_layers(obj)
    uv_layer = uv_layers.new(name="UVMap")
    
    # Set UV coordinates
    uv_coords = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    uv_layer = mesh.uv_layers[-1] # Getting the uv layer again for Blender 2.7x compatibility
    for i, loop in enumerate(mesh.loops):
        uv_layer.data[loop.index].uv = uv_coords[i]

    return obj

def flip_mesh_normals(obj):
    if not obj or obj.type != 'MESH': return

    # Create BMesh from object data
    bm = bmesh.new()
    bm.from_mesh(obj.data)

    if is_bl_newer_than(2, 80):
        for face in bm.faces:
            face.normal_flip()
    else:
        for face in bm.faces:
            bmesh.utils.face_flip(face)

    # Write changes back to the mesh
    bm.to_mesh(obj.data)
    bm.free()
    
    # Update viewport to show changes
    obj.data.update()

def fxaa_image(image, alpha_aware=True, bake_device='CPU', first_tile_only=False):
    T = time.time()
    print('FXAA: Doing FXAA pass on', image.name + '...')
    book = remember_before_bake()

    # Set active collection to be root collection
    if is_bl_newer_than(2, 80):
        ori_layer_collection = bpy.context.view_layer.active_layer_collection
        bpy.context.view_layer.active_layer_collection = bpy.context.view_layer.layer_collection

    # Create a plane for baking
    plane_obj = create_plane_object()
    prepare_bake_settings(book, [plane_obj], samples=1, margin=0, bake_device=bake_device)

    # Create temporary material
    mat = bpy.data.materials.new('__TEMP__')
    if hasattr(mat, 'use_nodes'): mat.use_nodes = True
    plane_obj.active_material = mat

    # Create nodes
    output = get_material_output(mat, create_one=True)
    emi = mat.node_tree.nodes.new('ShaderNodeEmission')

    target_tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    target_tex.image = image
    fxaa = mat.node_tree.nodes.new('ShaderNodeGroup')
    fxaa.node_tree = get_node_tree_lib(lib.FXAA)

    # Connect nodes
    mat.node_tree.links.new(emi.outputs[0], output.inputs[0])
    mat.node_tree.nodes.active = target_tex

    if image.source == 'TILED' and not first_tile_only:
        tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        width = image.size[0]
        height = image.size[1]

        # Copy image
        pixels = list(image.pixels)
        image_ori  = None
        image_copy = image.copy()
        image_copy.pixels = pixels

        # Straight over won't work if using fxaa nodes, need another bake pass
        if alpha_aware:
            image_ori = image.copy()
            image_ori.pixels = pixels

            uv_map = mat.node_tree.nodes.new('ShaderNodeUVMap')
            source_tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
            source_tex.image = image_copy

            straight_over = mat.node_tree.nodes.new('ShaderNodeGroup')
            straight_over.node_tree = get_node_tree_lib(lib.STRAIGHT_OVER)
            straight_over.inputs[1].default_value = 0.0

            mat.node_tree.links.new(uv_map.outputs[0], source_tex.inputs[0])
            mat.node_tree.links.new(source_tex.outputs[0], straight_over.inputs[2])
            mat.node_tree.links.new(source_tex.outputs[1], straight_over.inputs[3])
            mat.node_tree.links.new(straight_over.outputs[0], emi.inputs[0])

            # Bake
            print('FXAA: Baking straight over on', image.name + '...')
            bake_object_op()

            pixels_1 = list(image.pixels)
            image_copy.pixels = pixels_1

        # Fill fxaa nodes
        res_x = fxaa.node_tree.nodes.get('res_x')
        res_y = fxaa.node_tree.nodes.get('res_y')
        fxaa_uv_map = fxaa.node_tree.nodes.get('uv_map')
        tex_node = fxaa.node_tree.nodes.get('tex')
        tex = tex_node.node_tree.nodes.get('tex')

        res_x.outputs[0].default_value = width
        res_y.outputs[0].default_value = height
        tex.image = image_copy
        if not is_bl_newer_than(2, 80) :
            if image.colorspace_settings.name == get_srgb_name():
                tex.color_space = 'COLOR'
            else: tex.color_space = 'NONE'

        # Connect nodes again
        mat.node_tree.links.new(fxaa.outputs[0], emi.inputs[0])
        mat.node_tree.links.new(emi.outputs[0], output.inputs[0])

        print('FXAA: Baking FXAA on', image.name + '...')
        bake_object_op()

        # Copy original alpha to baked image
        if alpha_aware:
            print('FXAA: Copying original alpha to FXAA result of', image.name + '...')
            copy_image_channel_pixels(image_ori, image, 3, 3)

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # Remove temp images
        remove_datablock(bpy.data.images, image_copy, user=tex, user_prop='image')
        if image_ori : 
            remove_datablock(bpy.data.images, image_ori)

    # Remove temp datas
    print('FXAA: Removing temporary data of FXAA pass')
    if alpha_aware:
        if straight_over.node_tree.users == 1:
            remove_datablock(bpy.data.node_groups, straight_over.node_tree, user=straight_over, user_prop='node_tree')

    if fxaa.node_tree.users == 1:
        remove_datablock(bpy.data.node_groups, tex_node.node_tree, user=tex_node, user_prop='node_tree')
        remove_datablock(bpy.data.node_groups, fxaa.node_tree, user=fxaa, user_prop='node_tree')

    remove_datablock(bpy.data.materials, mat)
    remove_mesh_obj(plane_obj)

    # Recover settings
    recover_bake_settings(book)

    # Recover original active layer collection
    if is_bl_newer_than(2, 80):
        bpy.context.view_layer.active_layer_collection = ori_layer_collection

    print('FXAA:', image.name, 'FXAA pass is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')

    return image

# To avoid duplicate code, define the function here
def bake_alpha_to_vcol(obj, vcol_name):
    temp_vcol_alpha_name = '__temp__ucupaint_vertex_color_for_alpha_bake'
    # Creates temp vertex color for baking alpha
    temp_vcol = new_vertex_color(obj, temp_vcol_alpha_name)
    set_active_vertex_color(obj, temp_vcol)

    bake_object_op()
    
    vcols = get_vertex_colors(obj)
    temp_vcol = vcols.get(temp_vcol_alpha_name)
    target_vcol = vcols.get(vcol_name)
    
    # Speed up the process with numpy
    dim_rgba = 4
    temp_nvcol = numpy.zeros(len(temp_vcol.data) * dim_rgba, dtype=numpy.float32)
    target_nvcol = numpy.zeros(len(target_vcol.data) * dim_rgba, dtype=numpy.float32)
    
    temp_vcol.data.foreach_get('color', temp_nvcol)
    target_vcol.data.foreach_get('color', target_nvcol)
    temp_nvcol2D = temp_nvcol.reshape(-1, dim_rgba)
    target_nvcol2D = target_nvcol.reshape(-1, dim_rgba)

    # Moves the alpha of the temp vertex color to the target vertex color
    target_nvcol2D[:, 3] = temp_nvcol2D[:, 0]
    target_vcol.data.foreach_set('color', target_nvcol)   

    # Deletes the temp vertex color and resets the active vertex color
    vcols.remove(temp_vcol)
    set_active_vertex_color(obj, target_vcol)

def bake_to_vcol(mat, node, root_ch, objs, extra_channel=None, extra_multiplier=1.0, bake_alpha=False, vcol_name=''):

    yp = node.node_tree.yp

    # Create setup nodes
    emit = mat.node_tree.nodes.new('ShaderNodeEmission')

    if root_ch.special_type == 'NORMAL':

        norm = mat.node_tree.nodes.new('ShaderNodeGroup')
        if is_bl_newer_than(2, 80) and not is_bl_newer_than(3):
            norm.node_tree = get_node_tree_lib(lib.BAKE_NORMAL_ACTIVE_UV)
        else: norm.node_tree = get_node_tree_lib(lib.BAKE_NORMAL_ACTIVE_UV_300)

    # Get output node and remember original bsdf input
    output = get_material_output(mat, create_one=True)
    ori_bsdf = output.inputs[0].links[0].from_socket

    # Connect emit to output material
    mat.node_tree.links.new(emit.outputs[0], output.inputs[0])

    # Links to bake
    rgb = node.outputs[root_ch.name]
    if root_ch.special_type == 'NORMAL':
        rgb = create_link(mat.node_tree, rgb, norm.inputs[0])[0]

    if extra_channel:
        mul = simple_new_mix_node(mat.node_tree)
        mmixcol0, mmixcol1, mmixout = get_mix_color_indices(mul)
        mul.inputs[0].default_value = 1.0
        mul.inputs[mmixcol1].default_value = (extra_multiplier, extra_multiplier, extra_multiplier, 1.0)
        mul.blend_type = 'MULTIPLY'

        extra_rgb = node.outputs[extra_channel.name]
        extra_rgb = create_link(mat.node_tree, extra_rgb, mul.inputs[mmixcol0])[mmixout]

        add = simple_new_mix_node(mat.node_tree)
        amixcol0, amixcol1, amixout = get_mix_color_indices(add)
        add.inputs[0].default_value = 1.0
        add.blend_type = 'ADD'

        rgb = create_link(mat.node_tree, rgb, add.inputs[amixcol0])[amixout]
        create_link(mat.node_tree, extra_rgb, add.inputs[amixcol1])

    mat.node_tree.links.new(rgb, emit.inputs[0])

    # To avoid duplicate code, define the function here
    def bake_alpha_to_vcol():
        temp_vcol_alpha_name = '__temp__ucupaint_vertex_color_for_alpha_bake'
        for obj in objs:
            # Creates temp vertex color for baking alpha
            temp_vcol = new_vertex_color(obj, temp_vcol_alpha_name)
            set_active_vertex_color(obj, temp_vcol)
        bake_object_op()
        for obj in objs:
            vcols = get_vertex_colors(obj)
            temp_vcol = vcols.get(temp_vcol_alpha_name)
            target_vcol = vcols.get(vcol_name)
            
            # Speed up the process with numpy
            dim_rgba = 4
            temp_nvcol = numpy.zeros(len(temp_vcol.data) * dim_rgba, dtype=numpy.float32)
            target_nvcol = numpy.zeros(len(target_vcol.data) * dim_rgba, dtype=numpy.float32)
            
            temp_vcol.data.foreach_get('color', temp_nvcol)
            target_vcol.data.foreach_get('color', target_nvcol)
            temp_nvcol2D = temp_nvcol.reshape(-1, dim_rgba)
            target_nvcol2D = target_nvcol.reshape(-1, dim_rgba)

            # Moves the alpha of the temp vertex color to the target vertex color
            target_nvcol2D[:, 3] = temp_nvcol2D[:, 0]
            target_vcol.data.foreach_set('color', target_nvcol)   

            # Deletes the temp vertex color and resets the active vertex color
            vcols.remove(temp_vcol)
            set_active_vertex_color(obj, target_vcol)

    # Bake!
    # When bake_alpha is True and the channel type is 'VALUE', bake the alpha channel separately.
    if bake_alpha and root_ch.type == 'VALUE':
        bake_alpha_to_vcol()
    else:
        # Bake without alpha channel
        bake_object_op()
    
    # If bake_alpha is True and the channel type is 'RGB', Bake twice to merge Alpha channel
    if bake_alpha and root_ch.type == 'RGB': 

        # Get alpha output
        alpha_outp = None
        if root_ch.enable_alpha:
            alpha_outp = node.outputs.get(root_ch.name + io_suffix['ALPHA'])
        else:
            color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)
            if alpha_ch: alpha_outp = node.outputs.get(alpha_ch.name)

        if alpha_outp: 
            mat.node_tree.links.new(alpha_outp, emit.inputs[0])
            bake_alpha_to_vcol()

    # Remove temp nodes
    simple_remove_node(mat.node_tree, emit)
    if root_ch.special_type == 'NORMAL':
        simple_remove_node(mat.node_tree, norm)

    if extra_channel:
        simple_remove_node(mat.node_tree, mul)
        simple_remove_node(mat.node_tree, add)

    # Recover original bsdf
    mat.node_tree.links.new(ori_bsdf, output.inputs[0])

def get_valid_filepath(img, use_hdr):
    if img.filepath != '':
        prefix, ext = os.path.splitext(img.filepath)
        if use_hdr and not img.is_float:
            #if ext == '.png':
            return prefix + '.exr'
        elif not use_hdr and img.is_float:
            #if ext == '.exr':
            return prefix + '.png'

    return img.filepath

def is_baked_normal_without_bump_needed(root_ch):
    return (
        (not is_overlay_normal_empty(root_ch) and (any_layers_using_disp(root_ch) or any_layers_using_vdisp(root_ch))) or
        (root_ch.enable_subdiv_setup and (any_layers_using_disp(root_ch) or any_layers_using_vdisp(root_ch)))
    )

def safely_set_use_height_as_bump(root_ch, value, ori_halt_update=False):
    # NOTE: Enabling use height as bump without halt_update enabled will create unecessary displacement node
    yp = root_ch.id_data.yp

    yp.halt_update = True
    root_ch.use_height_as_bump = value
    yp.halt_update = ori_halt_update
    check_all_channel_ios(yp)

def get_bake_max_height(root_ch, mat=None, node=None, tex=None, emit=None):

    T = time.time()
    print('BAKE MAX HEIGHT: Doing Max Height baking on', root_ch.name + '...')

    tree = root_ch.id_data
    yp = tree.yp
    scene = bpy.context.scene
    if not mat: mat = get_active_material()
    if not node: node = get_active_ypaint_node()

    # Do setup first before baking
    book = {}
    ori_margin = scene.render.bake.margin
    high_margin = 1000
    ori_matout_inp = None
    if not tex and not emit:
        obj = bpy.context.object
        uv_layers = get_uv_layers(obj)
        if len(uv_layers) == 0: return
        uv_map = uv_layers[0].name
        mat_out = get_material_output(mat)
        if not mat_out: return

        book = remember_before_bake()
        prepare_bake_settings(book, [obj], yp, samples=1, margin=high_margin, uv_map=uv_map, bake_device='CPU', margin_type='EXTEND')

        tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
        emit = mat.node_tree.nodes.new('ShaderNodeEmission')

        # Connect emit to output material
        if len(mat_out.inputs[0].links) > 0:
            ori_matout_inp = mat_out.inputs[0].links[0].from_socket
        mat.node_tree.links.new(emit.outputs[0], mat_out.inputs[0])

        mat.node_tree.nodes.active = tex

    else:
        # Use high margin to make sure all pixels are covered
        scene.render.bake.margin = high_margin

    # Make sure height scale socket is available
    ori_use_height_as_bump = root_ch.use_height_as_bump
    ori_use_height_normalize = root_ch.use_height_normalize
    if root_ch.use_height_as_bump:
        safely_set_use_height_as_bump(root_ch, False)
        root_ch.use_height_normalize = True

    # Create target image
    if is_udim_supported():
        img = bpy.data.images.new(
            name='____MAXHEIGHT_TEMP', width=100, height=100, 
            alpha=False, tiled=False, float_buffer=True
        )
    else:
        img = bpy.data.images.new(
            name='____MAXHEIGHT_TEMP', width=100, height=100, 
            alpha=False, float_buffer=True
        )

    img.colorspace_settings.name = get_noncolor_name()
    tex.image = img

    # Connect max height output to emit node
    create_link(mat.node_tree, node.outputs[root_ch.name + io_suffix['SCALE']], 
            emit.inputs[0])

    # Bake
    print('BAKE MAX HEIGHT: Baking max height of ' + root_ch.name + ' channel...')
    bake_object_op()

    # Set baked max height image
    max_height_value = img.pixels[0]
    #end_max_height = check_new_node(tree, root_ch, 'end_max_height', 'ShaderNodeValue', 'Max Height')
    #end_max_height.outputs[0].default_value = max_height_value

    # Remove max height image
    remove_datablock(bpy.data.images, img, user=tex, user_prop='image')

    if len(book) > 0:
        # Reconnect original output connections
        if ori_matout_inp:
            mat.node_tree.links.new(ori_matout_inp, mat_out.inputs[0])

        # Delete temporary nodes
        simple_remove_node(mat.node_tree, tex)
        simple_remove_node(mat.node_tree, emit)

        # Recover settings
        recover_bake_settings(book, yp)
    else:
        # Recover margin
        scene.render.bake.margin = ori_margin

    # Recover props
    if root_ch.use_height_as_bump != ori_use_height_as_bump:
        safely_set_use_height_as_bump(root_ch, ori_use_height_as_bump)
    if root_ch.use_height_normalize != ori_use_height_normalize:
        root_ch.use_height_normalize = ori_use_height_normalize

    return max_height_value

def get_bake_properties_from_self(self):

    bprops = dotdict()

    # NOTE: Getting props from keys doesn't work
    #for prop in self.properties.keys():
    #    try: bprops[prop] = getattr(self, prop)
    #    except Exception as e: print(e)

    props = [
        'bake_device',
        'samples',
        'margin',
        'margin_type',
        'width',
        'height',
        'image_resolution',
        'use_custom_resolution',
        'name',
        'uv_map',
        'uv_map_1',
        'interpolation',
        'type',
        'use_cage',
        'cage_object_name',
        'cage_extrusion',
        'max_ray_distance',
        'use_transparent_for_missing_rays',
        'normalize',
        'ao_distance',
        'bevel_samples',
        'bevel_radius',
        'edge_detect_method',
        'wireframe_size',
        'wireframe_triangulated',
        'curvature_distance',
        'curvature_method',
        'multires_base',
        'target_type',
        'fxaa',
        'ssaa',
        'denoise',
        'channel_idx',
        'blend_type',
        'height_blend_type',
        'normal_blend_type',
        'normal_map_type',
        'hdr',
        'use_baked_disp',
        'flip_normals',
        'only_local',
        'subsurf_influence',
        'force_bake_all_polygons',
        'use_osl',
        'use_image_atlas',
        'use_udim',
        'blur',
        'blur_type',
        'blur_factor',
        'blur_size',
        'hide_source_objects'
    ]

    for prop in props:
        if hasattr(self, prop):
            bprops[prop] = getattr(self, prop)
        elif prop == 'hdr':
            bprops['hdr'] = False

    return bprops

def any_object_space_normal(yp):
    normal_root_ch = get_root_normal_channel(yp)
    if not normal_root_ch: return False

    for layer in yp.layers:
        if not layer.enable or layer.type == 'GROUP': continue

        norm_ch = get_normal_channel(layer)
        if not norm_ch: continue
        if not get_channel_enabled(norm_ch, layer, normal_root_ch): continue

        #if norm_ch.normal_map_type in {'NORMAL_MAP', 'BUMP_NORMAL_MAP'} and norm_ch.normal_space == 'OBJECT':
        if norm_ch.normal_space == 'OBJECT':
            return True

    return False

def get_posed_armatures_from_objects(objs):
    armature_objs = []
    for obj in objs:
        for mod in obj.modifiers:
            if mod.type == 'ARMATURE' and mod.object and mod.object.data.pose_position == 'POSE' and mod.object not in armature_objs:
                armature_objs.append(mod.object)

    return armature_objs

def set_related_armatures_to_rest_pose(objs):
    armature_objs = get_posed_armatures_from_objects(objs)
    for armature_obj in armature_objs:
        armature_obj.data.pose_position = 'REST'

    return armature_objs

def recover_rested_armature_objects(armature_objs):
    for armature_obj in armature_objs:
        armature_obj.data.pose_position = 'POSE'

def prepare_objs_before_baking(mat, yp, objs, uv_map, force_bake_all_polygons=False):

    scene = bpy.context.scene
    obj = bpy.context.object

    obook = dotdict()

    obook.temp_objs = []
    obook.ori_objs = []
    obook.ori_mat_ids = {}
    obook.ori_loop_locs = {}

    any_uv_geonodes = False

    # Original active object
    obook.obj = bpy.context.object
    obook.obj_select = get_object_select(obook.obj) if obook.obj else False

    for ob in objs:

        # NOTE: This code can freeze blender if there are too many polygons, but it's needed for Blender 2.83 and lower
        obook.ori_mat_ids[ob.name] = []
        obook.ori_loop_locs[ob.name] = []
        if not is_bl_newer_than(2, 90) and len(ob.data.materials) > 1:
            active_mat_id = [i for i, m in enumerate(ob.data.materials) if m == mat]
            if active_mat_id: active_mat_id = active_mat_id[0]
            else: continue

            # Get uv map
            uv_layers = get_uv_layers(ob)
            uvl = uv_layers.get(uv_map)

            for p in ob.data.polygons:

                # Set uv location to (0,0) if not using current material
                if uvl and not force_bake_all_polygons:
                    uv_locs = []
                    for li in p.loop_indices:
                        uv_locs.append(uvl.data[li].uv.copy())
                        if p.material_index != active_mat_id:
                            uvl.data[li].uv = Vector((0.0, 0.0))

                    obook.ori_loop_locs[ob.name].append(uv_locs)

                # Set active mat
                obook.ori_mat_ids[ob.name].append(p.material_index)
                p.material_index = active_mat_id

        # Check if any objects use geometry nodes to output uv
        if any(get_output_uv_names_from_geometry_nodes(ob)):
            any_uv_geonodes = True

    # Join objects if the number of objects is higher than one 
    # or if there are uvs generated by geometry nodes
    if (len(objs) > 1 or any_uv_geonodes) and not is_join_objects_problematic(yp, mat):

        # Make sure there's no missing vertex color on any objects
        fix_missing_object_vcols(yp, objs, enabled_only=True)

        obook.ori_objs = objs
        objs = obook.temp_objs = [get_merged_mesh_objects(scene, objs)]

    return objs, obook

def recover_objs_after_baking(objs, obook, uv_map):
    # Return to original objects
    if any(obook.ori_objs): objs = obook.ori_objs

    # Recover material index
    for ob in objs:
        if obook.ori_mat_ids[ob.name]:
            for i, p in enumerate(ob.data.polygons):
                if obook.ori_mat_ids[ob.name][i] != p.material_index:
                    p.material_index = obook.ori_mat_ids[ob.name][i]

        if obook.ori_loop_locs[ob.name]:

            # Get uv map
            uv_layers = get_uv_layers(ob)
            uvl = uv_layers.get(uv_map)

            # Recover uv locations
            if uvl:
                for i, p in enumerate(ob.data.polygons):
                    for j, li in enumerate(p.loop_indices):
                        uvl.data[li].uv = obook.ori_loop_locs[ob.name][i][j]

    # Remove temporary objects
    for o in obook.temp_objs:
        remove_mesh_obj(o)

    # Recover active object
    if obook.obj != None:
        set_active_object(obook.obj)
        if get_object_select(obook.obj) != obook.obj_select:
            set_object_select(obook.obj, obook.obj_select)

    return objs

def do_image_post_process(image, bprops, alpha_enabled=False, bake_device='CPU', force_denoise_off=False):

    # Dithering
    if bprops.use_dithering and not image.is_float:
        dither_image(image, dither_intensity=bprops.dither_intensity, alpha_aware=alpha_enabled)

    # Denoise
    if not force_denoise_off:
        if bprops.denoise and is_bl_newer_than(2, 81):
            denoise_image(image)

    # AA process
    if bprops.aa_level > 1:
        width, height = get_btprops_width_height(bprops)
        image, _ = resize_image(
            image, width, height, 
            image.colorspace_settings.name,
            alpha_aware=alpha_enabled, bake_device=bake_device
        )

    # FXAA doesn't work with hdr image
    if bprops.fxaa and not image.is_float:
        fxaa_image(image, alpha_enabled, bake_device=bake_device)

    return image

def get_bake_target_default_color(node, bt, any_linear_ch):
    yp = node.node_tree.yp

    color = []
    for i, letter in enumerate(rgba_letters):
        btc = getattr(bt, letter)
        root_ch = yp.channels.get(btc.channel_name)
        if root_ch:
            if root_ch.special_type == 'NORMAL':
                if btc.subchannel_index in {'0', '1'}:
                    color.append(0.5)
                else: color.append(1.0)

            elif root_ch.special_type == 'HEIGHT' and (root_ch.use_height_normalize or bt.height_normalize) and not layer_common.any_height_input_layer(yp):
                color.append(0.5)

            elif root_ch.type == 'VALUE':
                val = node.inputs[root_ch.name].default_value
                color.append(val)

            else:
                if btc.subchannel_index in {'0', '1', '2'}:
                    channel_idx = get_channel_index(root_ch)

                    # NOTE: Sometimes user like to add solid color as base color rather than edit the channel background color
                    # So check the first layer that uses solid color that has no masks and use it as bake background color
                    base_solid_color = None
                    for layer in yp.layers:
                        if not layer.enable or layer.type != 'COLOR' or len(layer.masks) > 0 or layer.parent_idx != -1: continue
                        c = layer.channels[channel_idx]
                        if not c.enable or c.override: continue
                        source = get_layer_source(layer)
                        if source:
                            base_solid_color = source.outputs[0].default_value
                            break

                    if base_solid_color != None:
                        col = base_solid_color
                    else: col = node.inputs[root_ch.name].default_value

                    val = col[i]
                    if not any_linear_ch:
                        val = linear_to_srgb_per_element(val)
                    color.append(val)

                else: color.append(1.0)
        else:
            color.append(btc.default_value)

    return tuple(color)

def copy_vcol_channels(source, target, source_idx, target_idx):
    dim_rgba = 4
    temp_nvcol = numpy.zeros(len(source.data) * dim_rgba, dtype=numpy.float32)
    target_nvcol = numpy.zeros(len(target.data) * dim_rgba, dtype=numpy.float32)
    
    source.data.foreach_get('color', temp_nvcol)
    target.data.foreach_get('color', target_nvcol)
    temp_nvcol2D = temp_nvcol.reshape(-1, dim_rgba)
    target_nvcol2D = target_nvcol.reshape(-1, dim_rgba)

    # Moves the alpha of the temp vertex color to the target vertex color
    target_nvcol2D[:, target_idx] = temp_nvcol2D[:, source_idx]
    target.data.foreach_set('color', target_nvcol)   

def normalize_image_using_numpy(image, value_span=1.0, channel_ids=[]):
    T = time.time()
    print('NORMALIZE: Doing Normalize pass on', image.name + '...')

    if image.source == 'TILED': tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        width, height = image.size
        num_channels = image.channels  # Usually 4 (RGBA)

        pixels = numpy.empty(width * height * num_channels, dtype=numpy.float32)
        image.pixels.foreach_get(pixels)

        # Reshape
        pixels = pixels.reshape((height, width, num_channels))

        # Divide then add
        pixels[:, :, channel_ids] /= value_span
        pixels[:, :, channel_ids] += 0.5

        # Update image
        image.pixels.foreach_set(pixels.ravel())
        image.update()

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    print('NORMALIZE:', image.name, 'normalize pass is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')

    return image

def normalize_image_using_compositor(image, value_span=1.0, channel_ids=[]):
    T = time.time()
    print('NORMALIZE: Doing Normalize pass on', image.name + '...')

    # Preparing settings
    book = prepare_composite_settings(use_hdr=image.is_float)
    scene = bpy.context.scene

    # Set up compositor
    tree = get_compositor_node_tree(scene)
    composite = get_compositor_output_node(tree)

    if not any(channel_ids): channel_ids = [0, 1, 2]

    # Load image
    image_node = tree.nodes.new('CompositorNodeImage')
    image_node.image = image

    # Separate and Combine Color
    sep = tree.nodes.new('CompositorNodeSeparateColor')
    comb = tree.nodes.new('CompositorNodeCombineColor')

    # Connect
    tree.links.new(image_node.outputs[0], sep.inputs['Image'])

    # Multiply add nodes
    maths = []
    for i in range(4):
        if i in channel_ids:
            m = tree.nodes.new('ShaderNodeMath')
            m.operation = 'MULTIPLY_ADD'
            m.inputs[1].default_value = 1 / (value_span) #*2) # Multiplier
            m.inputs[2].default_value = 0.5 # Addend
            maths.append(m)

            tree.links.new(sep.outputs[i], m.inputs[0])
            tree.links.new(m.outputs[0], comb.inputs[i])
        else:
            tree.links.new(sep.outputs[i], comb.inputs[i])

    tree.links.new(comb.outputs[0], composite.inputs[0])

    if image.source == 'TILED': tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    # Get temporary filepath
    ext = 'exr' if image.is_float else 'png'
    filepath = os.path.join(tempfile.gettempdir(), 'TEST_RENDER__.' + ext)

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # Set render resolution
        scene.render.resolution_x = image.size[0]
        scene.render.resolution_y = image.size[1]

        # Render image!
        bpy.ops.render.render()

        # Save the image
        render_result = next(img for img in bpy.data.images if img.type == "RENDER_RESULT")
        render_result.save_render(filepath)
        temp_image = bpy.data.images.load(filepath)

        # Copy image pixels
        copy_image_pixels(temp_image, image)

        # Remove temp image
        remove_datablock(bpy.data.images, temp_image)
        os.remove(filepath)

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    # Recover settings
    recover_composite_settings(book)

    print('NORMALIZE:', image.name, 'normalize pass is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')
    return image

def get_image_channel_span_value(image, channel_idx=0):

    if image.source == 'TILED': tilenums = [tile.number for tile in image.tiles]
    else: tilenums = [1001]

    max_val = 0.0
    min_val = 0.0

    value_span = 0.0

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        # TODO: UDIM image process
        width, height = image.size
        channels = image.channels
        
        # Copy pixel buffer into a NumPy array
        pixels = numpy.empty(width * height * channels, dtype=numpy.float32)
        image.pixels.foreach_get(pixels)
        
        # Reshape to (Height, Width, Channels)
        pixels_reshaped = pixels.reshape((height, width, channels))
        
        # Get the minimum and maximum value in that channel
        max_val = numpy.max(pixels_reshaped[:, :, channel_idx])
        min_val = numpy.min(pixels_reshaped[:, :, channel_idx])

        # Get value span based on minmax value
        span = max(abs(min_val), abs(max_val)) * 2
        if span > value_span:
            value_span = span

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    return value_span

def normalize_height_image_by_pixel(bt, image):
    yp = bt.id_data.yp

    # Get bake target channel that point to height channel
    ids_to_use = []
    for i, letter in enumerate(rgba_letters):
        btc = getattr(bt, letter)
        root_ch = yp.channels.get(btc.channel_name)
        if root_ch and root_ch.special_type == 'HEIGHT':
            ids_to_use.append(i)
    if not any(ids_to_use): return

    idx_to_use = ids_to_use[0]
    height_span = get_image_channel_span_value(image, idx_to_use)

    #normalize_image_using_numpy(image, value_span=height_span, channel_ids=ids_to_use)
    normalize_image_using_compositor(image, value_span=height_span, channel_ids=ids_to_use)

    return height_span

def get_btprops_width_height(btprops):
    width = btprops.width if btprops.use_custom_resolution else int(btprops.image_resolution)
    height = btprops.height if btprops.use_custom_resolution else int(btprops.image_resolution)

    return width, height

def bake_bake_target(mat, node, bt, btprops, objs=[], do_objects_setup=True, bake_device='CPU', use_osl=False):

    if not any(objs): objs = get_all_objects_with_same_materials(mat)

    tree = node.node_tree
    yp = tree.yp
    ypup = get_user_preferences()
    scene = bpy.context.scene

    book = remember_before_bake(yp)

    # Disable use baked first
    if yp.use_baked:
        yp.use_baked = False

    # Check used channels
    channels = get_bake_target_channels(bt)

    # Normal and height channel
    normal_root_ch = get_root_normal_channel(yp)
    height_root_ch = get_root_height_channel(yp)
    height_ch_idx = get_channel_index(height_root_ch)

    any_linear_ch = any([c for c in channels if c.colorspace == 'LINEAR' or c.special_type == 'NORMAL'])
    any_normal_ch = any([c for c in channels if c.special_type == 'NORMAL'])
    any_height_ch = any([c for c in channels if c.special_type == 'HEIGHT'])
    any_vdm_ch = any([c for c in channels if c.special_type == 'VDISP'])
    any_non_clamped_ch = any([c for c in channels if c.use_clamp and c.special_type not in {'HEIGHT', 'NORMAL'}])

    # Checking if all channel sources are from normal channel
    # NOTE: Assuming there's only one normal channel, which what's currently possible
    all_normal_ch = True
    if any_normal_ch:

        r_found = False
        g_found = False
        b_found = False

        for letter in rgba_letters:
            if letter == 'a': continue

            # Check if all the channels are used
            btc = getattr(bt, letter)
            if btc.subchannel_index == '0': r_found = True
            elif btc.subchannel_index == '1': g_found = True
            elif btc.subchannel_index == '2': b_found = True

            # Check if there's other channel
            root_ch = yp.channels.get(btc.channel_name)
            if not root_ch or root_ch != normal_root_ch:
                all_normal_ch = False
                break

        if not r_found or not g_found or not b_found:
            all_normal_ch = False

    tangent_sign_calculation = False
    if BL28_HACK and any_normal_ch and is_bl_newer_than(2, 80) and not is_bl_newer_than(3) and bpy.context.object in objs:

        obj = bpy.context.object
        if len(yp.uvs) < MAX_VERTEX_DATA - len(get_vertex_colors(obj)):
            print('INFO: Calculating tangent sign before bake...')
            tangent_sign_calculation = True

            # Update tangent sign vertex color
            for uv in yp.uvs:
                tangent_process = tree.nodes.get(uv.tangent_process)
                if tangent_process:
                    tangent_process.inputs['Backface Always Up'].default_value = 1.0 if yp.enable_backface_always_up else 0.0
                    #tangent_process.inputs['Blender 2.8 Cycles Hack'].default_value = 1.0
                    tansign = tangent_process.node_tree.nodes.get('_tangent_sign')
                    vcol = refresh_tangent_sign_vcol(obj, uv.name)
                    if vcol: tansign.attribute_name = vcol.name

    # Enable disabled layers if needed
    disabled_layers = []
    if btprops.bake_disabled_layers:
        disabled_layers = [layer for layer in yp.layers if not layer.enable]
        for layer in disabled_layers:
            layer.enable = True 

    ## Check if there no layer using the channels
    #no_layer_using = False
    #if len(channels) > 0:

    #    # Check if any layer is using the channels
    #    layer_found = False
    #    for ch in channels:
    #        if is_any_layer_using_channel(ch, node):
    #            layer_found = True
    #            break
    #    if not layer_found:
    #        no_layer_using = True

    # Vertex color baking
    is_vcol_baking = bt.data_type == 'VCOL'

    # NOTE: Vertex color baking probably better off without merging objects
    do_actual_objects_setup = do_objects_setup and not is_vcol_baking

    # Objects setup
    if do_actual_objects_setup:
        objs, obook = prepare_objs_before_baking(mat, yp, objs, btprops.uv_map, btprops.force_bake_all_polygons)

    # Width and height
    width, height = get_btprops_width_height(btprops)

    # AA setup
    margin = btprops.margin * btprops.aa_level
    width = width * btprops.aa_level
    height = height * btprops.aa_level

    # Prepare bake settings
    prepare_bake_settings(
        book, objs, yp, btprops.samples, margin, btprops.uv_map, disable_problematic_modifiers=True, 
        bake_device=bake_device, margin_type=btprops.margin_type, use_osl=use_osl,
        bake_target='VERTEX_COLORS' if is_vcol_baking else 'IMAGE_TEXTURES'
    )

    ## Check if baking fake lighting is necessary
    ## NOTE: Only needed for Blender 2.80 or less because those are the only versions that can use non-baked fake lighting as bump
    #ori_bprops_name = bprops['name'] if bprops else ''
    #if not is_bl_newer_than(2, 81) and normal_root_ch in channel:
    #    normal_ch_idx = get_channel_index(normal_root_ch)
    #    for lay in yp.layers:
    #        if not lay.enable: continue
    #        if normal_ch_idx >= len(lay.channels): continue
    #        ch = lay.channels[normal_ch_idx]
    #        if not ch.enable: continue
    #        bake_happened = False

    #        if lay.type in {'HEMI'} and not lay.use_baked:
    #            bprops['name'] = 'Baked ' + lay.name
    #            bprops['hdr'] = is_bl_newer_than(2, 80)
    #            bake_entity_as_image(lay, bprops, set_image_to_entity=True)
    #            bake_happened = True

    #        for mask in lay.masks:
    #            if mask.type in {'HEMI'} and not mask.use_baked:
    #                bprops['name'] = 'Baked ' + mask.name
    #                bprops['hdr'] = is_bl_newer_than(2, 80)
    #                bake_entity_as_image(mask, bprops, set_image_to_entity=True)
    #                bake_happened = True

    #        if bake_happened:
    #            reconnect_layer_nodes(lay)
    #            rearrange_layer_nodes(lay)

    # Flag to bake max height from pixels
    normalize_height_using_pixel_values = any_height_ch and bt.height_normalize and layer_common.any_height_input_layer(yp)

    # Check for hdr
    use_hdr = bt.hdr or normalize_height_using_pixel_values

    # Linear channel will use non color
    # And also make sure color with alpha doesn't use noncolor
    color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)
    use_noncolor = any_linear_ch and not (len(channels) == 2 and color_ch and color_ch.colorspace == 'SRGB' and color_ch in channels and alpha_ch in channels)

    # Get default color
    color = get_bake_target_default_color(node, bt, use_noncolor)

    # Need to convert base colorspace
    if use_hdr and use_noncolor:
        color = (
            linear_to_srgb_per_element(color[0]),
            linear_to_srgb_per_element(color[1]),
            linear_to_srgb_per_element(color[2]),
            color[3]
        )

    # Check if udim image is needed based on number of tiles
    tilenums = [1001]
    if btprops.use_udim and not is_vcol_baking:
        tilenums = UDIM.get_tile_numbers(objs, btprops.uv_map)

    # Get output node and remember original bsdf input
    output = get_material_output(mat, create_one=True)
    ori_bsdf = output.inputs[0].links[0].from_socket if len(output.inputs[0].links) > 0 else None

    # Create setup nodes
    tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    emit = mat.node_tree.nodes.new('ShaderNodeEmission')
    combine_xyz = mat.node_tree.nodes.new('ShaderNodeCombineXYZ')
    rgb_to_bw = mat.node_tree.nodes.new('ShaderNodeRGBToBW')

    separate_xyzs = []
    for i in range(4):
        separate_xyzs.append(mat.node_tree.nodes.new('ShaderNodeSeparateXYZ'))

    inverts = []
    for i in range(4):
        inv = mat.node_tree.nodes.new('ShaderNodeMath')
        inv.operation = 'SUBTRACT'
        inv.inputs[0].default_value = 1.0
        inverts.append(inv)

    # Set tex as active node
    mat.node_tree.nodes.active = tex

    img = None
    old_img = None
    vcol_name = bt.name

    baked_node = tree.nodes.get(bt.baked_node)

    if is_vcol_baking:
        if baked_node and baked_node.type == 'ATTRIBUTE':
            vcol_name = baked_node.attribute_name
        for obj in objs:
            vcols = get_vertex_colors(obj)
            vcol = vcols.get(vcol_name)

            # Check if the attribute has correct data type and domain
            if vcol and (vcol.data_type != bt.vcol_data_type or vcol.domain != bt.vcol_domain):
                # Remove vcol
                vcols.remove(vcol)
                vcol = None

            # Create new vcol
            if not vcol:
                vcol = new_vertex_color(obj, vcol_name, bt.vcol_data_type, bt.vcol_domain, color_fill=color)

            # Make sure it has the corect data type
            set_active_vertex_color(obj, vcol)
    else:
        img = baked_node.image if baked_node and baked_node.image else None
        img_name = img.name if img else bt.name
        filepath = img.filepath if img else ''

        if img and (
                img.size[0] != width or img.size[1] != height or
                (img.source == 'TILED' and not btprops.use_udim) or
                (img.source != 'TILED' and btprops.use_udim) or
                (img.is_float != use_hdr)
                ):
            old_img = img
            img = None
            if (old_img.source == 'TILED' and not btprops.use_udim) or (old_img.source != 'TILED' and btprops.use_udim):
                filepath = ''

    if not baked_node:
        # Set nodes
        if is_vcol_baking:
            baked_node = check_new_node(tree, bt, 'baked_node', 'ShaderNodeAttribute')
        else:
            baked_node = check_new_node(tree, bt, 'baked_node', 'ShaderNodeTexImage')

    # Set legacy colorspace
    if hasattr(baked_node, 'color_space'):
        if use_noncolor:
            baked_node.color_space = 'NONE'
        else: baked_node.color_space = 'COLOR'

    # Set interpolation
    if not is_vcol_baking:
        baked_node.interpolation = btprops.interpolation

        # Bake target that uses global settings will always use 'Cubic' interpolation for height and vdm
        if not bt or bt.bake_settings == 'GLOBAL':
            if hasattr(btprops, 'use_float_for_displacement') and any_height_ch:
                baked_node.interpolation = 'Cubic'
            if hasattr(btprops, 'use_float_for_vector_displacement') and any_vdm_ch:
                baked_node.interpolation = 'Cubic'
        
    if not is_vcol_baking:
        # Create new image
        if not img:
            if btprops.use_udim:

                # Create new udim image
                img = bpy.data.images.new(
                    name=img_name, width=width, height=height,
                    alpha=True, tiled=True,
                    float_buffer = use_hdr
                )

                # Fill tiles
                for tilenum in tilenums:
                    UDIM.fill_tile(img, tilenum, color, width, height)

                UDIM.initial_pack_udim(img, color)

            else:
                # Create new standard image
                img = bpy.data.images.new(
                    name=img_name, width=width, height=height, alpha=True,
                    float_buffer = use_hdr
                )
                img.generated_type = 'BLANK'

            # Set image base color
            if hasattr(img, 'use_alpha'):
                img.use_alpha = True

            # Set filepath
            if filepath != '' and (
                    (btprops.use_udim and '.<UDIM>.' in filepath) or 
                    (not btprops.use_udim and '.<UDIM>.' not in filepath)
                ):
                img.filepath = filepath

        # Set the colorspace
        if use_hdr:
            img.colorspace_settings.name = get_linear_color_name()
        elif use_noncolor:
            img.colorspace_settings.name = get_noncolor_name()
        else: img.colorspace_settings.name = get_srgb_name()

        # Reset image by the base color
        if img.source != 'TILED':
            img.source = 'GENERATED'
            img.generated_color = color

    # Check if normal need no bump
    no_bump_normal = any_normal_ch and height_root_ch and not bt.normal_includes_height and not is_vcol_baking

    # Remember height channel settings
    if height_root_ch:
        ori_use_height_normalize = height_root_ch.use_height_normalize
        ori_use_height_as_bump = height_root_ch.use_height_as_bump

    ## Original displacement connection
    ori_disp_from_node = ''
    ori_disp_from_socket = ''

    ## Remove displacement link early if displacement setup is enabled and the current channel is not normal channel
    ##if normal_root_ch and any_height_ch and not height_root_ch.use_height_as_bump:
    if (normal_root_ch and not any_normal_ch) or no_bump_normal:
        #if root_ch != normal_root_ch:
        # Disconnect displacement for non-normal channel
        for link in output.inputs['Displacement'].links:
            ori_disp_from_node = link.from_node.name
            ori_disp_from_socket = link.from_socket.name
            mat.node_tree.links.remove(link)
            break
    #    else:
    #        # Reconnect displacement for normal channel
    #        from_node = mat.node_tree.nodes.get(ori_disp_from_node)
    #        from_socket = from_node.outputs.get(ori_disp_from_socket) if from_node else None
    #        if from_socket:
    #            mat.node_tree.links.new(from_socket, output.inputs['Displacement'])

    # Disable use height as bump when baking normal not including height
    if no_bump_normal:
        if height_root_ch.use_height_as_bump:
            safely_set_use_height_as_bump(height_root_ch, False)

    # Dealing with height channel 
    if any_height_ch:

        # Normalize height option
        if bt.height_normalize:
            height_root_ch.use_height_normalize = not normalize_height_using_pixel_values

        if height_root_ch.use_height_normalize:
            inp_height = node.inputs.get(height_root_ch.name)
            inp_scale = node.inputs.get(height_root_ch.name + io_suffix['SCALE'])
            ori_default_height_scale = inp_scale.default_value if inp_scale else 1.0

            # NOTE: Set height input scale to 0.0 since it can affect the bake result
            if len(inp_height.links) == 0 and inp_height.default_value == 0.0 and inp_scale: 
                ori_default_height_scale = inp_scale.default_value
                inp_scale.default_value = 0.0

        # Make sure height output exists by disabling use_height_as_bump
        if height_root_ch.use_height_as_bump:
            safely_set_use_height_as_bump(height_root_ch, False)

    # RGB to bake
    rgb = None

    # Normal pass
    bsdf = None
    norm = None
    norm_tex = None
    norm_img = None
    norm_attr = None
    ori_normal_space = scene.render.bake.normal_space
    if any_normal_ch:

        rgb = node.outputs.get(normal_root_ch.name)

        # NOTE: Object space normal layers currently will gives less accurate result when baking using BSDF
        if is_bl_newer_than(3) and not any_object_space_normal(yp):
            # Use principled bsdf for Blender 2.80+
            bsdf = mat.node_tree.nodes.new('ShaderNodeBsdfPrincipled')

            # Baking normal from diffuse bsdf
            scene.cycles.bake_type = 'NORMAL'
            scene.render.bake.normal_space = 'TANGENT'

            # Map the channels
            if all_normal_ch:
                for i, letter in enumerate(rgba_letters):
                    if letter == 'a': continue
                    btc = getattr(bt, letter)
                    subch = 'POS_' if not btc.invert_value else 'NEG_'
                    if btc.subchannel_index == '0': subch += 'X'
                    elif btc.subchannel_index == '1': subch += 'Y'
                    elif btc.subchannel_index == '2': subch += 'Z'

                    if i == 0: scene.render.bake.normal_r = subch
                    elif i == 1: scene.render.bake.normal_g = subch
                    elif i == 2: scene.render.bake.normal_b = subch

            # Connect bsdf node to output
            if rgb: mat.node_tree.links.new(rgb, bsdf.inputs['Normal'])
            mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

            # HACK: Sometimes the bsdf node need color socket to be also connected
            for rch in yp.channels:
                if rch.type == 'RGB':
                    soc = node.outputs.get(rch.name)
                    if soc: 
                        mat.node_tree.links.new(soc, bsdf.inputs[0])
                        break

        else:
            # Use custom normal calculation for legacy blender
            norm = mat.node_tree.nodes.new('ShaderNodeGroup')
            if is_bl_newer_than(3) or not is_bl_newer_than(2, 80):
                norm.node_tree = get_node_tree_lib(lib.BAKE_NORMAL_ACTIVE_UV_300)
            else: norm.node_tree = get_node_tree_lib(lib.BAKE_NORMAL_ACTIVE_UV)

            # Custom normal calculation setup
            if rgb: rgb = create_link(mat.node_tree, rgb, norm.inputs[0])[0]
            else: rgb = norm.outputs[0]

            mat.node_tree.links.new(rgb, emit.inputs[0])
            mat.node_tree.links.new(emit.outputs[0], output.inputs[0])

        if not all_normal_ch:

            if not is_vcol_baking:
                # Copy image
                norm_img = img.copy()

                # Set normal image target
                tex.image = norm_img
            else:
                for obj in objs:
                    # Use temp vertex color for baking normal
                    vcols = get_vertex_colors(obj)
                    temp_vcol = vcols.get(TEMP_VCOL)
                    if not temp_vcol: temp_vcol = new_vertex_color(obj, TEMP_VCOL, bt.vcol_data_type, bt.vcol_domain)
                    set_active_vertex_color(obj, temp_vcol)

            # Bake normal
            bake_object_op(scene.cycles.bake_type)

            if norm_img:
                # Set baked normal to node
                norm_tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
                norm_tex.image = norm_img
            else:
                norm_attr = mat.node_tree.nodes.new('ShaderNodeAttribute')
                norm_attr.attribute_name = TEMP_VCOL

                # Set back to target vcol
                for obj in objs:
                    vcols = get_vertex_colors(obj)
                    vcol = vcols.get(vcol_name)
                    set_active_vertex_color(obj, vcol)

            # Set back bake type to 'EMIT'
            scene.cycles.bake_type = 'EMIT'

    # Links to bake
    if not any_normal_ch or not all_normal_ch:
        for i, letter in enumerate(rgba_letters):
            if letter == 'a': continue
            btc = getattr(bt, letter)
            root_ch = yp.channels.get(btc.channel_name)
            soc = node.outputs.get(root_ch.name) if root_ch else None

            if root_ch:
                if root_ch == normal_root_ch and (norm_tex or norm_attr):

                    if btc.subchannel_index == '3':
                        if norm_tex:
                            mat.node_tree.links.new(norm_tex.outputs[0], rgb_to_bw.inputs[0])
                        else: mat.node_tree.links.new(norm_attr.outputs['Color'], rgb_to_bw.inputs[0])
                        soc = rgb_to_bw.outputs[0]
                    else:
                        if norm_tex:
                            mat.node_tree.links.new(norm_tex.outputs[0], separate_xyzs[i].inputs[0])
                        else: mat.node_tree.links.new(norm_attr.outputs['Color'], separate_xyzs[i].inputs[0])
                        soc = separate_xyzs[i].outputs[int(btc.subchannel_index)]
                    
                elif soc and root_ch.type != 'VALUE':
                    if btc.subchannel_index == '3':
                        mat.node_tree.links.new(soc, rgb_to_bw.inputs[0])
                        soc = rgb_to_bw.outputs[0]
                    else:
                        mat.node_tree.links.new(soc, separate_xyzs[i].inputs[0])
                        soc = separate_xyzs[i].outputs[int(btc.subchannel_index)]
                
            if soc:
                if btc.invert_value:
                    mat.node_tree.links.new(soc, inverts[i].inputs[1])
                    soc = inverts[i].outputs[0]

                mat.node_tree.links.new(soc, combine_xyz.inputs[i])
            else:
                inp = combine_xyz.inputs[i]
                if inp:
                    for link in inp.links:
                        mat.node_tree.links.remove(link)
                    inp.default_value = btc.default_value

        # Connect combined xyz/rgb to emit node
        rgb = combine_xyz.outputs[0]
        mat.node_tree.links.new(rgb, emit.inputs[0])

        # Connect emit node to output
        mat.node_tree.links.new(emit.outputs[0], output.inputs[0])

    # Set image to tex node
    if img: tex.image = img

    # No need to bake if there is no channel used
    if len(channels) > 0:
        # Bake!
        extra_label = ''
        if not is_vcol_baking: 
            extra_label += ' Size='+str(width)+'x'+str(height)
        print('BAKE TARGET: Baking', bt.name+'...'+extra_label)
        bake_object_op(scene.cycles.bake_type)

    # Revert back the original bake settings
    scene.cycles.bake_type = 'EMIT'
    if scene.render.bake.normal_space != ori_normal_space:
        scene.render.bake.normal_space = ori_normal_space

    # For alpha socket
    root_ch = yp.channels.get(bt.a.channel_name) if bt.a.channel_name != '' else None
    soc = node.outputs.get(bt.a.channel_name) if bt.a.channel_name != '' else None

    # Alpha pass
    if root_ch and soc:

        alpha_img = None
        alpha_base_color = (color[3], color[3], color[3], 1.0)
        if not is_vcol_baking:
            # Create temp image
            alpha_img = img.copy()
            if alpha_img.source != 'TILED':
                alpha_img.source = 'GENERATED'
                alpha_img.generated_color = alpha_base_color
            alpha_img.colorspace_settings.name = get_noncolor_name()
        else:
            for obj in objs:
                # Use temp vertex color for baking alpha
                vcols = get_vertex_colors(obj)
                temp_vcol = vcols.get(TEMP_VCOL_1)
                if not temp_vcol: temp_vcol = new_vertex_color(obj, TEMP_VCOL_1, bt.vcol_data_type, bt.vcol_domain)
                set_active_vertex_color(obj, temp_vcol)

        if root_ch == normal_root_ch and (norm_tex or norm_attr):
            if bt.a.subchannel_index == '3':
                if norm_tex: mat.node_tree.links.new(norm_tex.outputs[0], rgb_to_bw.inputs[0])
                else: mat.node_tree.links.new(norm_attr.outputs['Color'], rgb_to_bw.inputs[0])
                soc = rgb_to_bw.outputs[0]
            else:
                if norm_tex: mat.node_tree.links.new(norm_tex.outputs[0], separate_xyzs[3].inputs[0])
                else: mat.node_tree.links.new(norm_attr.outputs['Color'], separate_xyzs[3].inputs[0])
                soc = separate_xyzs[3].outputs[int(bt.a.subchannel_index)]
        elif root_ch.type != 'VALUE':
            if bt.a.subchannel_index == '3':
                mat.node_tree.links.new(soc, rgb_to_bw.inputs[0])
                soc = rgb_to_bw.outputs[0]
            else:
                mat.node_tree.links.new(soc, separate_xyzs[3].inputs[0])
                soc = separate_xyzs[3].outputs[int(bt.a.subchannel_index)]

        if bt.a.invert_value:
            mat.node_tree.links.new(soc, inverts[3].inputs[1])
            soc = inverts[3].outputs[0]

        mat.node_tree.links.new(soc, emit.inputs[0])

        if alpha_img: 
            tex.image = alpha_img

            # Set temp filepath
            if img.source == 'TILED':
                # Fill tiles
                for tilenum in tilenums:
                    UDIM.fill_tile(alpha_img, tilenum, alpha_base_color, width, height)

                alpha_img.name = '__TEMP__'
                UDIM.initial_pack_udim(alpha_img)

        # Bake
        print('BAKE CHANNEL: Baking alpha of ' + bt.name + ' channel...')
        bake_object_op()

        if alpha_img:
            # Set tile pixels
            for tilenum in tilenums:

                # Swap tile
                if tilenum != 1001:
                    UDIM.swap_tile(img, 1001, tilenum)
                    UDIM.swap_tile(alpha_img, 1001, tilenum)

                # Copy alpha
                copy_image_channel_pixels(alpha_img, img, 0, 3)

                # Swap tile again to recover
                if tilenum != 1001:
                    UDIM.swap_tile(img, 1001, tilenum)
                    UDIM.swap_tile(alpha_img, 1001, tilenum)

            # Remove temp image
            remove_datablock(bpy.data.images, alpha_img, user=tex, user_prop='image')

        else:
            for obj in objs:
                vcols = get_vertex_colors(obj)
                temp_vcol = vcols.get(TEMP_VCOL_1)
                vcol = vcols.get(vcol_name)

                # Copy temp_vcol to vcol
                copy_vcol_channels(temp_vcol, vcol, 0, 3)

                # Back to baked vcol
                set_active_vertex_color(obj, vcol)

                # Remove temp vcol
                vcols.remove(temp_vcol)

    # Replace old image
    if old_img: 
        replace_image(old_img, img)
    elif img: baked_node.image = img

    if is_vcol_baking:
        baked_node.attribute_name = vcol_name

    # Max height pass
    max_height_value = 1.0
    if any_height_ch and normalize_height_using_pixel_values and img:
        max_height_value = normalize_height_image_by_pixel(bt, img)

    if any_height_ch and height_root_ch and height_root_ch.use_height_normalize:
        # Bake maximum height / height scale
        max_height_value = get_bake_max_height(height_root_ch, mat, node, tex, emit)

        # Recover default height scale value
        inp_height = node.inputs.get(height_root_ch.name)
        inp_scale = node.inputs.get(height_root_ch.name + io_suffix['SCALE'])
        if len(inp_height.links) == 0 and inp_height.default_value == 0.0 and inp_scale: 
            inp_scale.default_value = ori_default_height_scale

    if any_height_ch and ((height_root_ch and height_root_ch.use_height_normalize) or normalize_height_using_pixel_values):
        max_value_node = check_new_node(tree, bt, 'max_value_node', 'ShaderNodeValue', 'Max '+height_root_ch.name+' Value')
        max_value_node.outputs[0].default_value = max_height_value

    # Remove nodes
    simple_remove_node(mat.node_tree, tex, remove_data = tex.image != img and img != None)
    simple_remove_node(mat.node_tree, emit)
    simple_remove_node(mat.node_tree, combine_xyz)
    simple_remove_node(mat.node_tree, rgb_to_bw)
    for n in separate_xyzs:
        simple_remove_node(mat.node_tree, n)
    for n in inverts:
        simple_remove_node(mat.node_tree, n)
    if bsdf: simple_remove_node(mat.node_tree, bsdf)
    if norm: simple_remove_node(mat.node_tree, norm)
    if norm_tex:
        if norm_img:
            remove_datablock(bpy.data.images, norm_img, user=norm_tex, user_prop='image')
        simple_remove_node(mat.node_tree, norm_tex)

    if norm_attr:
        simple_remove_node(mat.node_tree, norm_attr)

        # Remove temp vcol
        for obj in objs:
            vcols = get_vertex_colors(obj)
            temp_vcol = vcols.get(TEMP_VCOL)
            set_active_vertex_color(obj, temp_vcol)

    # Recover displacement link
    if ori_disp_from_node != '':
        nod = mat.node_tree.nodes.get(ori_disp_from_node)
        if nod: 
            soc = nod.outputs.get(ori_disp_from_socket)
            if soc:
                mat.node_tree.links.new(soc, output.inputs['Displacement'])

    # Recover original bsdf
    if ori_bsdf:
        mat.node_tree.links.new(ori_bsdf, output.inputs[0])

    # Recover disabled layers
    if btprops.bake_disabled_layers:
        for layer in disabled_layers:
            layer.enable = False

    # Recover height channel
    if height_root_ch:
        if height_root_ch.use_height_as_bump != ori_use_height_as_bump:
            safely_set_use_height_as_bump(height_root_ch, ori_use_height_as_bump)
        if height_root_ch.use_height_normalize != ori_use_height_normalize:
            height_root_ch.use_height_normalize = ori_use_height_normalize

    # Recover hack
    if BL28_HACK and any_normal_ch and tangent_sign_calculation and is_bl_newer_than(2, 80) and not is_bl_newer_than(3):
        print('INFO: Recovering tangent sign after bake...')
        # Refresh tangent sign hacks
        update_enable_tangent_sign_hacks(yp, bpy.context)

    # Recover objects setup
    if do_actual_objects_setup:
        recover_objs_after_baking(objs, obook, btprops.uv_map)

    # Recover bake settings
    recover_bake_settings(book, yp)

    # Post process
    if len(channels) > 0 and img:
        alpha_enabled = yp.channels.get(bt.a.channel_name) != None
        # NOTE: Force denoise off for height and non-clamped channels since it can clamp the image
        force_denoise_off = False
        if (any_height_ch and not bt.height_normalize) or any_non_clamped_ch: 
            force_denoise_off = True
        img = do_image_post_process(img, btprops, alpha_enabled, bake_device=bake_device, force_denoise_off=force_denoise_off)

    return img

def bake_channel(
        uv_map, mat, node, root_ch, width=1024, height=1024, target_layer=None, use_hdr=False, 
        aa_level=1, force_use_udim=False, tilenums=[], interpolation='Linear', 
        use_float_for_displacement=False, use_float_for_normal=False, bprops=None
    ):

    print('BAKE CHANNEL: Baking', root_ch.name + ' channel...' + 'size=' + str(width) + 'x' + str(height))

    tree = node.node_tree
    yp = tree.yp
    ypup = get_user_preferences()
    scene = bpy.context.scene

    channel_idx = get_channel_index(root_ch)

    # Check if udim image is needed based on number of tiles
    if tilenums == []:
        objs = get_all_objects_with_same_materials(mat)
        tilenums = UDIM.get_tile_numbers(objs, uv_map)

    # Check if baking fake lighting is necessary
    # NOTE: Only needed for Blender 2.80 or less because those are the only versions that can use non-baked fake lighting as bump
    ori_bprops_name = bprops['name'] if bprops else ''
    if not is_bl_newer_than(2, 81) and root_ch.special_type == 'NORMAL':
        for lay in yp.layers:
            if not lay.enable: continue
            if channel_idx >= len(lay.channels): continue
            ch = lay.channels[channel_idx]
            if not ch.enable: continue
            bake_happened = False

            if lay.type in {'HEMI'} and not lay.use_baked:
                bprops['name'] = 'Baked ' + lay.name
                bprops['hdr'] = is_bl_newer_than(2, 80)
                bake_entity_as_image(lay, bprops, set_image_to_entity=True)
                bake_happened = True

            for mask in lay.masks:
                if mask.type in {'HEMI'} and not mask.use_baked:
                    bprops['name'] = 'Baked ' + mask.name
                    bprops['hdr'] = is_bl_newer_than(2, 80)
                    bake_entity_as_image(mask, bprops, set_image_to_entity=True)
                    bake_happened = True

            if bake_happened:
                reconnect_layer_nodes(lay)
                rearrange_layer_nodes(lay)

    # Recover bprops name
    if ori_bprops_name != '': bprops['name'] = ori_bprops_name

    ch = None
    img = None
    segment = None
    if target_layer:
        if target_layer.type != 'IMAGE':
            return False

        source = get_layer_source(target_layer)
        if not source.image:
            return False

        if source.image.yia.is_image_atlas and target_layer.segment_name != '':
            segment = source.image.yia.segments.get(target_layer.segment_name)
        elif source.image.yua.is_udim_atlas and target_layer.segment_name != '':
            segment = source.image.yua.segments.get(target_layer.segment_name)
        else:
            img_name = source.image.name
            # Set new name for original image
            source.image.name = get_unique_name(img_name, bpy.data.images)
            img = source.image.copy()
            img.name = img_name

        ch = target_layer.channels[channel_idx]

    # Get color and alpha channel
    color_ch, alpha_ch = get_color_alpha_ch_pairs(yp)
    alpha_enabled = root_ch.enable_alpha or (alpha_ch and root_ch == color_ch and alpha_ch.alpha_combine_to_baked_color)

    # Check if udim will be used
    use_udim = force_use_udim or len(tilenums) > 1 or (segment and segment.id_data.source == 'TILED')

    # Get output node and remember original bsdf input
    output = get_material_output(mat, create_one=True)
    ori_bsdf = output.inputs[0].links[0].from_socket

    # Create setup nodes
    tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    emit = mat.node_tree.nodes.new('ShaderNodeEmission')

    # Normal baking need special node setup
    bsdf = None
    norm = None
    if root_ch.special_type == 'NORMAL':

        # NOTE: Object space normal layers currently will gives less accurate result when baking using BSDF
        if is_bl_newer_than(2, 80) and not any_object_space_normal(yp):
            # Use principled bsdf for Blender 2.80+
            bsdf = mat.node_tree.nodes.new('ShaderNodeBsdfPrincipled')
        else:
            # Use custom normal calculation for legacy blender
            norm = mat.node_tree.nodes.new('ShaderNodeGroup')
            norm.node_tree = get_node_tree_lib(lib.BAKE_NORMAL_ACTIVE_UV_300)

    # Set tex as active node
    mat.node_tree.nodes.active = tex

    # Get normal and height channel pair
    normal_root_ch, height_root_ch = get_normal_height_ch_pairs(yp)

    # Original displacement connection
    ori_disp_from_node = ''
    ori_disp_from_socket = ''

    # Remove displacement link early if displacement setup is enabled and the current channel is not normal channel
    if height_root_ch and not height_root_ch.use_height_as_bump:
        if root_ch != normal_root_ch:
            # Disconnect displacement for non-normal channel
            for link in output.inputs['Displacement'].links:
                ori_disp_from_node = link.from_node.name
                ori_disp_from_socket = link.from_socket.name
                mat.node_tree.links.remove(link)
                break
        else:
            # Reconnect displacement for normal channel
            from_node = mat.node_tree.nodes.get(ori_disp_from_node)
            from_socket = from_node.outputs.get(ori_disp_from_socket) if from_node else None
            if from_socket:
                mat.node_tree.links.new(from_socket, output.inputs['Displacement'])

    # Connect emit to output material
    mat.node_tree.links.new(emit.outputs[0], output.inputs[0])

    # Image name
    if segment:
        img_name = '__TEMP_SEGMENT_'
        filepath = ''
    elif not img:
        img_name = tree.name + ' ' + root_ch.name
        filepath = ''
    else:
        img_name = img.name
        #filepath = img.filepath
        filepath = get_valid_filepath(img, use_hdr)

    if not target_layer:
        # Set nodes
        baked = tree.nodes.get(root_ch.baked)
        # Some user reported baked node can accidentally used by multiple channels,
        # So it's better to check if the baked node is unique per channel
        if not baked or not is_root_ch_prop_node_unique(root_ch, 'baked'):
            baked = new_node(tree, root_ch, 'baked', 'ShaderNodeTexImage', 'Baked ' + root_ch.name)
        if hasattr(baked, 'color_space'):
            if root_ch.colorspace == 'LINEAR' or root_ch.special_type == 'NORMAL':
                baked.color_space = 'NONE'
            else: baked.color_space = 'COLOR'
        baked.interpolation = interpolation
        
        # Normal related nodes
        if root_ch.special_type == 'NORMAL':
            baked_normal = tree.nodes.get(root_ch.baked_normal)
            if not baked_normal:
                baked_normal = new_node(tree, root_ch, 'baked_normal', 'ShaderNodeNormalMap', 'Baked Normal')
            baked_normal.uv_map = uv_map

            baked_normal_prep = tree.nodes.get(root_ch.baked_normal_prep)
            if not baked_normal_prep:
                baked_normal_prep = new_node(
                    tree, root_ch, 'baked_normal_prep',
                    'ShaderNodeGroup', 'Baked Normal Preparation'
                )
                if is_bl_newer_than(2, 80):
                    baked_normal_prep.node_tree = get_node_tree_lib(lib.NORMAL_MAP_PREP)
                else: baked_normal_prep.node_tree = get_node_tree_lib(lib.NORMAL_MAP_PREP_LEGACY)

        # Check if image is available
        if baked.image:
            img_name = baked.image.name
            if root_ch.special_type == 'NORMAL':
                filepath = baked.image.filepath
            else: filepath = get_valid_filepath(baked.image, use_hdr)
            baked.image.name = '____TEMP'

    if not img:

        if segment:
            if source.image.yia.is_image_atlas:
                width = segment.width
                height = segment.height

                if source.image.yia.color == 'WHITE':
                    color = (1.0, 1.0, 1.0, 1.0)
                elif source.image.yia.color == 'BLACK':
                    color = (0.0, 0.0, 0.0, 1.0)
                else: color = (0.0, 0.0, 0.0, 0.0)
            else:
                copy_dict = {}
                segment_tilenums = UDIM.get_udim_segment_tilenums(segment)
                tilenums = UDIM.get_udim_segment_base_tilenums(segment)

                color = segment.base_color

        elif root_ch.special_type == 'NORMAL':
            color = (0.5, 0.5, 1.0, 1.0)

        elif root_ch.special_type == 'HEIGHT' and root_ch.use_height_normalize:
            color = (0.5, 0.5, 0.5, 1.0)

        elif root_ch.type == 'VALUE':
            val = node.inputs[root_ch.name].default_value
            color = (val, val, val, 1.0)

        elif alpha_enabled:
            color = (0.0, 0.0, 0.0, 1.0)

        else:
            # NOTE: Sometimes user like to add solid color as base color rather than edit the channel background color
            # So check the first layer that uses solid color that has no masks and use it as bake background color
            base_solid_color = None
            for layer in yp.layers:
                if not layer.enable or layer.type != 'COLOR' or len(layer.masks) > 0 or layer.parent_idx != -1: continue
                c = layer.channels[channel_idx]
                if not c.enable or c.override: continue
                source = get_layer_source(layer)
                if source:
                    base_solid_color = source.outputs[0].default_value
                    break

            if base_solid_color != None:
                col = base_solid_color
            else: col = node.inputs[root_ch.name].default_value

            col = Color((col[0], col[1], col[2]))
            col = linear_to_srgb(col)
            color = (col.r, col.g, col.b, 1.0)

        # Create new image
        #if force_use_udim or len(tilenums) > 1 or (segment and segment.id_data.source == 'TILED'):
        if use_udim:

            # Create new udim image
            img = bpy.data.images.new(
                name=img_name, width=width, height=height,
                alpha=True, tiled=True,
                float_buffer = (root_ch.special_type == 'NORMAL' and use_float_for_normal) or use_hdr
            )

            # Fill tiles
            if segment:
                for i, tilenum in enumerate(tilenums):
                    tile = source.image.tiles.get(segment_tilenums[i])
                    copy_dict[tilenum] = segment_tilenums[i]
                    if tile: UDIM.fill_tile(img, tilenum, color, tile.size[0], tile.size[1])
            else:
                for tilenum in tilenums:
                    UDIM.fill_tile(img, tilenum, color, width, height)

            UDIM.initial_pack_udim(img, color)

        else:
            # Create new standard image
            img = bpy.data.images.new(
                name=img_name, width=width, height=height, alpha=True,
                float_buffer = (root_ch.special_type == 'NORMAL' and use_float_for_normal) or use_hdr
            )
            img.generated_type = 'BLANK'

        # Set image base color
        if hasattr(img, 'use_alpha'):
            img.use_alpha = True
        img.generated_color = color

        # Set filepath
        if filepath != '' and (
                (use_udim and '.<UDIM>.' in filepath) or 
                (not use_udim and '.<UDIM>.' not in filepath)
            ):
            img.filepath = filepath

        # Set colorspace to linear
        if root_ch.colorspace == 'LINEAR' or root_ch.special_type == 'NORMAL' or (root_ch.special_type != 'NORMAL' and use_hdr):
            img.colorspace_settings.name = get_noncolor_name()
        else: img.colorspace_settings.name = get_srgb_name()

    if root_ch.special_type == 'HEIGHT':

        if root_ch.use_height_normalize:
            inp_height = node.inputs.get(root_ch.name)
            inp_scale = node.inputs.get(root_ch.name + io_suffix['SCALE'])
            ori_default_height_scale = inp_scale.default_value if inp_scale else 1.0

            # NOTE: Set height input scale to 0.0 since it can affect the bake result
            if len(inp_height.links) == 0 and inp_height.default_value == 0.0 and inp_scale: 
                ori_default_height_scale = inp_scale.default_value
                inp_scale.default_value = 0.0

        # Make sure height output exists by disabling use_height_as_bump
        ori_use_height_as_bump = root_ch.use_height_as_bump
        if root_ch.use_height_as_bump:
            safely_set_use_height_as_bump(root_ch, False)

    # Set image to tex node
    tex.image = img

    # Links to bake
    rgb = node.outputs[root_ch.name]

    if root_ch.special_type == 'NORMAL':
        if norm:
            # Custom normal calculation setup
            rgb = create_link(mat.node_tree, rgb, norm.inputs[0])[0]
            mat.node_tree.links.new(rgb, emit.inputs[0])
        elif bsdf:
            # Baking normal from diffuse bsdf
            ori_normal_space = scene.render.bake.normal_space
            scene.cycles.bake_type = 'NORMAL'
            scene.render.bake.normal_space = 'TANGENT'

            # Connect bsdf node to output
            mat.node_tree.links.new(rgb, bsdf.inputs['Normal'])
            mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

            # HACK: Sometimes the bsdf node need color socket to be also connected
            for rch in yp.channels:
                if rch.type == 'RGB':
                    soc = node.outputs.get(rch.name)
                    if soc: 
                        mat.node_tree.links.new(soc, bsdf.inputs[0])
                        break
    else:
        mat.node_tree.links.new(rgb, emit.inputs[0])

    # Bake!
    print('BAKE CHANNEL: Baking main image of ' + root_ch.name + ' channel...')
    bake_object_op(scene.cycles.bake_type)

    # Revert back the original bake settings
    if root_ch.special_type == 'NORMAL' and bsdf:
        scene.cycles.bake_type = 'EMIT'
        scene.render.bake.normal_space = ori_normal_space
        mat.node_tree.links.new(emit.outputs[0], output.inputs[0])

    # Bake normal without bump/displacement
    norm_img = None
    if height_root_ch and root_ch.special_type == 'NORMAL':

        # Disable use height as bump so normal output doesn't have bump data
        ori_height_as_bump = height_root_ch.use_height_as_bump
        if height_root_ch.use_height_as_bump:
            safely_set_use_height_as_bump(height_root_ch, False)

        baked_normal_no_disp = tree.nodes.get(root_ch.baked_normal_no_disp)
        if not baked_normal_no_disp:
            baked_normal_no_disp = new_node(
                tree, root_ch, 'baked_normal_no_disp', 'ShaderNodeTexImage', 
                'Baked ' + root_ch.name + ' Overlay Only'
            )
            if hasattr(baked_normal_no_disp, 'color_space'):
                baked_normal_no_disp.color_space = 'NONE'

        if baked_normal_no_disp.image:
            norm_img_name = baked_normal_no_disp.image.name
            filepath = baked_normal_no_disp.image.filepath
            #filepath = get_valid_filepath(baked_normal_no_disp.image, use_hdr)
            baked_normal_no_disp.image.name = '____NORM_TEMP'
        else:
            norm_img_name = tree.name + ' ' + root_ch.name + ' without Displacement'

        # Create target image
        norm_img = img.copy()
        norm_img.name = norm_img_name
        norm_img.colorspace_settings.name = get_noncolor_name()
        color = (0.5, 0.5, 1.0, 1.0)

        if img.source == 'TILED':
            UDIM.fill_tiles(norm_img, color)
            UDIM.initial_pack_udim(norm_img, color)
        else: 
            norm_img.generated_color = color
            if filepath != '' and (
                    (use_udim and '.<UDIM>.' in filepath) or 
                    (not use_udim and '.<UDIM>.' not in filepath)
                ):
                norm_img.filepath = filepath

        tex.image = norm_img

        # Disconnect displacement before baking
        ori_disp_node = ''
        ori_disp_socket = ''
        for link in output.inputs['Displacement'].links:
            ori_disp_node = link.from_node.name
            ori_disp_socket = link.from_socket.name
            mat.node_tree.links.remove(link)

        # Preparing for normal baking
        if bsdf:
            scene.cycles.bake_type = 'NORMAL'
            scene.render.bake.normal_space = 'TANGENT'
            mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

        # Bake
        print('BAKE CHANNEL: Baking normal without bump image of ' + root_ch.name + ' channel...')
        bake_object_op(scene.cycles.bake_type)

        # Recover normal baking related
        if bsdf:
            scene.cycles.bake_type = 'EMIT'
            scene.render.bake.normal_space = ori_normal_space
            mat.node_tree.links.new(emit.outputs[0], output.inputs[0])

        # Recover displacement connection
        from_node = mat.node_tree.nodes.get(ori_disp_node)
        from_socket = from_node.outputs.get(ori_disp_socket) if from_node else None
        if from_socket:
            mat.node_tree.links.new(from_socket, output.inputs['Displacement'])

        # Set baked normal without bump image
        if baked_normal_no_disp.image:
            temp = baked_normal_no_disp.image
            img_users = get_all_image_users(baked_normal_no_disp.image)
            for user in img_users:
                user.image = norm_img
            remove_datablock(bpy.data.images, temp)
        else:
            baked_normal_no_disp.image = norm_img

        # Recover height as bump
        if height_root_ch.use_height_as_bump != ori_height_as_bump:
            safely_set_use_height_as_bump(height_root_ch, ori_height_as_bump)

    if root_ch.special_type == 'HEIGHT':

        if root_ch.use_height_normalize:

            # Bake maximum height / height scale
            max_height_value = get_bake_max_height(root_ch, mat, node, tex, emit)
            if not target_layer:
                end_max_height = check_new_node(tree, root_ch, 'end_max_height', 'ShaderNodeValue', 'Max Height')
                end_max_height.outputs[0].default_value = max_height_value
            elif ch: set_entity_prop_value(ch, 'bump_distance', max_height_value)

            # Recover default height scale value
            inp_height = node.inputs.get(root_ch.name)
            inp_scale = node.inputs.get(root_ch.name + io_suffix['SCALE'])
            if len(inp_height.links) == 0 and inp_height.default_value == 0.0 and inp_scale: 
                inp_scale.default_value = ori_default_height_scale
            
        if root_ch.use_height_as_bump != ori_use_height_as_bump:
            safely_set_use_height_as_bump(root_ch, ori_use_height_as_bump)

    # Bake alpha
    if alpha_enabled:

        # Create temp image
        alpha_img = img.copy()
        alpha_img.colorspace_settings.name = get_noncolor_name()

        if root_ch.enable_alpha:
            create_link(mat.node_tree, node.outputs[root_ch.name + io_suffix['ALPHA']], emit.inputs[0])
        else: create_link(mat.node_tree, node.outputs[alpha_ch.name], emit.inputs[0])

        tex.image = alpha_img

        # Set temp filepath
        if img.source == 'TILED':
            alpha_img.name = '__TEMP__'
            UDIM.initial_pack_udim(alpha_img)

        # Bake
        print('BAKE CHANNEL: Baking alpha of ' + root_ch.name + ' channel...')
        bake_object_op()

        # Set tile pixels
        for tilenum in tilenums:

            # Swap tile
            if tilenum != 1001:
                UDIM.swap_tile(img, 1001, tilenum)
                UDIM.swap_tile(alpha_img, 1001, tilenum)

            # Copy alpha
            copy_image_channel_pixels(alpha_img, img, 0, 3)

            # Swap tile again to recover
            if tilenum != 1001:
                UDIM.swap_tile(img, 1001, tilenum)
                UDIM.swap_tile(alpha_img, 1001, tilenum)

        # Remove temp image
        remove_datablock(bpy.data.images, alpha_img, user=tex, user_prop='image')

    if not target_layer:
        # Set image to baked node and replace all previously original users
        if baked.image:
            temp = baked.image
            img_users = get_all_image_users(baked.image)
            for user in img_users:
                user.image = img
            remove_datablock(bpy.data.images, temp)
        else:
            baked.image = img

    simple_remove_node(mat.node_tree, tex, remove_data = tex.image != img)
    simple_remove_node(mat.node_tree, emit)
    if bsdf: simple_remove_node(mat.node_tree, bsdf)
    if norm: simple_remove_node(mat.node_tree, norm)

    # Recover displacement link
    if ori_disp_from_node != '':
        nod = mat.node_tree.nodes.get(ori_disp_from_node)
        if nod: 
            soc = nod.outputs.get(ori_disp_from_socket)
            if soc:
                mat.node_tree.links.new(soc, output.inputs['Displacement'])

    # Recover original bsdf
    mat.node_tree.links.new(ori_bsdf, output.inputs[0])

    # Set image to target layer
    if target_layer:
        ori_img = source.image

        if segment:
            if ori_img.yia.is_image_atlas:
                copy_image_pixels(img, ori_img, segment)
            else:
                UDIM.copy_tiles(img, ori_img, copy_dict)

            # Remove temp image
            remove_datablock(bpy.data.images, img)
        else:
            source.image = img
            safe_remove_image(ori_img)

        return True

def is_object_bakeable(obj):
    if obj.type != 'MESH': return False
    if hasattr(obj, 'hide_viewport') and obj.hide_viewport: return False
    if len(get_uv_layers(obj)) == 0: return False
    if len(obj.data.polygons) == 0: return False

    return True

def get_bakeable_objects_and_meshes(mat, cage_object=None):
    objs = []
    meshes = []

    for ob in get_scene_objects():
        if not is_object_bakeable(ob): continue
        if cage_object and cage_object == ob: continue

        # Do not bake objects with hide_render on
        if ob.hide_render: continue
        if not in_renderable_layer_collection(ob): continue

        for i, m in enumerate(ob.data.materials):
            if m == mat:
                ob.active_material_index = i
                if ob not in objs and ob.data not in meshes:
                    objs.append(ob)
                    meshes.append(ob.data)

    return objs, meshes

def fill_wireframe_uvs(obj, temp_uv, scale_uv):
    # Map every face to the unit square for the border distance shader:
    # quads take the four corners, triangles three of them with a negated
    # height so the shader also draws their diagonal third edge, and ngons
    # sit at the center where nothing draws, leaving their edges to their
    # neighboring faces
    me = obj.data
    npf, nl, nv = len(me.polygons), len(me.loops), len(me.vertices)
    if npf == 0 or nl == 0: return

    lt = numpy.empty(npf, dtype=numpy.int64); me.polygons.foreach_get('loop_total', lt)
    ls = numpy.empty(npf, dtype=numpy.int64); me.polygons.foreach_get('loop_start', ls)
    lv = numpy.empty(nl, dtype=numpy.int64); me.loops.foreach_get('vertex_index', lv)
    co = numpy.empty(nv * 3, dtype=numpy.float32); me.vertices.foreach_get('co', co); co.shape = (-1, 3)
    mw = numpy.array(obj.matrix_world, dtype=numpy.float32)
    cow = co @ mw[:3, :3].T + mw[:3, 3]

    # Face world extents, the first edge spans u and the closing edge v
    v0 = cow[lv[ls]]
    width = numpy.linalg.norm(cow[lv[ls + 1]] - v0, axis=1)
    height = numpy.linalg.norm(cow[lv[ls + lt - 1]] - v0, axis=1)
    height = numpy.where(lt == 3, -height, height)

    jf = numpy.arange(nl) - numpy.repeat(ls, lt)
    n = numpy.repeat(lt, lt)
    corner = numpy.minimum(jf, 3)
    u = numpy.where((corner == 1) | (corner == 2), 1.0, 0.0)
    v = numpy.where(corner >= 2, 1.0, 0.0)
    tri = n == 3
    u = numpy.where(tri, (jf >= 1).astype(numpy.float64), u)
    v = numpy.where(tri, (jf == 2).astype(numpy.float64), v)
    ngon = n > 4
    u = numpy.where(ngon, 0.5, u)
    v = numpy.where(ngon, 0.5, v)

    uvs = numpy.empty((nl, 2), dtype=numpy.float32)
    uvs[:, 0] = u
    uvs[:, 1] = v
    temp_uv.data.foreach_set('uv', uvs.ravel())
    scales = numpy.empty((nl, 2), dtype=numpy.float32)
    scales[:, 0] = numpy.repeat(width, lt)
    scales[:, 1] = numpy.repeat(height, lt)
    scale_uv.data.foreach_set('uv', scales.ravel())

def bake_to_entity(bprops, overwrite_img=None, segment=None):

    T = time.time()
    mat = get_active_material()
    node = get_active_ypaint_node()
    yp = node.node_tree.yp
    scene = bpy.context.scene
    obj = bpy.context.object
    channel_idx = int(bprops.channel_idx) if 'channel_idx' in bprops and len(yp.channels) > 0 else -1

    rdict = {}
    rdict['message'] = ''

    if not obj:
        rdict['message'] = "There's no active object!"
        return rdict

    if bprops.type == 'SELECTED_VERTICES' and obj.mode != 'EDIT':
        rdict['message'] = "Should be in edit mode!"
        return rdict

    if bprops.target_type == 'MASK' and len(yp.layers) == 0:
        rdict['message'] = "Mask need active layer!"
        return rdict

    if bprops.type in {'THICKNESS', 'CURVATURE', 'BEVEL_NORMAL', 'BEVEL_MASK'} and not is_bl_newer_than(2, 80):
        rdict['message'] = "Blender 2.80+ is needed to use this feature!"
        return rdict

    if bprops.type in {'MULTIRES_NORMAL', 'MULTIRES_DISPLACEMENT'} and not is_bl_newer_than(2, 80):
        rdict['message'] = "Blender 2.80+ is needed to use this feature!"
        return rdict

    if (hasattr(obj, 'hide_viewport') and obj.hide_viewport) or obj.hide_render:
        rdict['message'] = "Please unhide render and viewport of the active object!"
        return rdict

    if bprops.type == 'FLOW' and (bprops.uv_map == '' or bprops.uv_map_1 == '' or bprops.uv_map == bprops.uv_map_1):
        rdict['message'] = "UVMap and Straight UVMap cannot be the same or empty!"
        return rdict

    # Get cage object
    cage_object = None
    if bprops.type.startswith('OTHER_OBJECT_') and bprops.use_cage and bprops.cage_object_name != '':
        cage_object = bpy.data.objects.get(bprops.cage_object_name)
        if cage_object:

            if any([mod for mod in cage_object.modifiers if mod.type not in {'ARMATURE'}]) or any([mod for mod in obj.modifiers if mod.type not in {'ARMATURE'}]):
                rdict['message'] = "Mesh modifiers is not working with cage object for now!"
                return rdict

            if len(cage_object.data.polygons) != len(obj.data.polygons):
                rdict['message'] = "Invalid cage object, the cage mesh must have the same number of faces as the active object!"
                return rdict

    objs = [obj] if is_object_bakeable(obj) else []
    if mat.users > 1:
        objs, meshes = get_bakeable_objects_and_meshes(mat, cage_object)

    # Count multires objects
    multires_count = 0
    if bprops.type.startswith('MULTIRES_'):
        for ob in objs:
            if get_multires_modifier(ob):
                multires_count += 1

    if not objs or (bprops.type.startswith('MULTIRES_') and multires_count == 0):
        rdict['message'] = "No valid objects found to bake!"
        return rdict

    do_overwrite = False
    overwrite_image_name = ''
    if overwrite_img:
        do_overwrite = True
        overwrite_image_name = overwrite_img.name

    # Get other objects for other object baking
    other_objs = []
    
    # To hold temporary objects
    temp_objs = []
    instanced_temp_objs = []

    if bprops.type.startswith('OTHER_OBJECT_'):

        # Get other objects based on selected objects with different material
        for o in bpy.context.selected_objects:
            if o in objs or not o.data or not hasattr(o.data, 'materials'): continue
            if mat.name not in o.data.materials:
                other_objs.append(o)

        # Try to get other_objects from bake info
        if overwrite_img:

            bi = segment.bake_info if segment else overwrite_img.y_bake_info

            scene_objs = get_scene_objects()
            for oo in bi.other_objects:
                if is_bl_newer_than(2, 79):
                    ooo = oo.object
                else: ooo = scene_objs.get(oo.object_name)

                if ooo:
                    if is_bl_newer_than(2, 80):
                        # Check if object is on current view layer
                        layer_cols = get_object_parent_layer_collections([], bpy.context.view_layer.layer_collection, ooo)
                        if ooo not in other_objs and any(layer_cols):
                            other_objs.append(ooo)
                    else:
                        o = scene_objs.get(ooo.name)
                        if o and o not in other_objs:
                            other_objs.append(o)

        if bprops.type == 'OTHER_OBJECT_EMISSION':
            other_mats, other_sockets, other_defaults, other_alpha_sockets, other_alpha_defaults, ori_mat_no_nodes, instanced_temp_objs = prepare_other_objs_colors(yp, other_objs)

        elif bprops.type == 'OTHER_OBJECT_CHANNELS':
            ch_other_objects, ch_other_mats, ch_other_sockets, ch_other_defaults, ch_other_default_weights, ch_other_alpha_sockets, ch_other_alpha_defaults, ori_mat_no_nodes, instanced_temp_objs = prepare_other_objs_channels(yp, other_objs)

        else: instanced_temp_objs = realize_particle_instances(other_objs)

        # Add temporary instanced objects to other objects list
        other_objs.extend(instanced_temp_objs)

        if not other_objs:
            if overwrite_img:
                rdict['message'] = "No source objects found! They're probably deleted!"
                return rdict
            else: 
                rdict['message'] = "Source objects must be selected and it should have different material!"
                return rdict

    # Get tile numbers
    tilenums = [1001]
    if bprops.use_udim:
        tilenums = UDIM.get_tile_numbers(objs, bprops.uv_map)

    # Remember things
    book = remember_before_bake(yp, mat=mat)

    # FXAA doesn't work with hdr image
    # FXAA also does not works well with baked image with alpha, so other object bake will use SSAA instead
    use_fxaa = not bprops.hdr and bprops.fxaa and not bprops.type.startswith('OTHER_OBJECT_')

    # For now SSAA only works with other object and wireframe baking
    use_ssaa = bprops.ssaa and (bprops.type.startswith('OTHER_OBJECT_') or bprops.type == 'WIREFRAME')

    # Denoising only available for AO bake for now
    use_denoise = bprops.denoise and bprops.type in {'AO', 'THICKNESS', 'BEVEL_MASK', 'BEVEL_NORMAL'} and is_bl_newer_than(2, 81)

    # SSAA will multiply size by 2 then resize it back
    if use_ssaa:
        width = bprops.width * 2
        height = bprops.height * 2
    else:
        width = bprops.width
        height = bprops.height

    # If use baked disp, need to bake normal and height map first
    disp_setup_changes = False
    height_root_ch = get_root_height_channel(yp)
    if height_root_ch and bprops.use_baked_disp and not bprops.type.startswith('MULTIRES_') and height_root_ch.use_height_as_bump:
        displacement_common.enable_displacement_setup(mat, yp, objs, use_adaptive_subdivision=True)
        disp_setup_changes = True

    # Sometimes Cavity bake will create temporary objects
    if (bprops.type == 'CAVITY' and (bprops.subsurf_influence or bprops.use_baked_disp)):

        # NOTE: Baking cavity with subdiv setup can only happen if there's only one object and no UDIM
        if is_bl_newer_than(4, 2) and len(objs) == 1 and not bprops.use_udim and height_root_ch and height_root_ch.enable_subdiv_setup:

            # Check if there's VDM layer
            vdm_layer = get_first_vdm_layer(yp)
            vdm_uv_name = vdm_layer.uv_name if vdm_layer else bprops.uv_map

            # Get baked combined vdm image
            combined_vdm_image = vector_displacement.get_combined_vdm_image(objs[0], vdm_uv_name, width=bprops.width, height=bprops.height)

            # Bake tangent and bitangent
            # NOTE: Only bake the first object tangent since baking combined mesh can cause memory leak at the moment
            tanimage, bitimage = vector_displacement.get_tangent_bitangent_images(objs[0], bprops.uv_map)

            # Duplicate object
            temp_objs.extend([get_merged_mesh_objects(scene, objs, True, disable_problematic_modifiers=False)])
            objs = temp_objs

            # Use VDM loader geometry nodes
            # NOTE: Geometry nodes currently does not support UDIM, so using UDIM will cause wrong bake result
            set_active_object(objs[0])
            vdm_loader = vector_displacement_lib.get_vdm_loader_geotree(bprops.uv_map, combined_vdm_image, tanimage, bitimage, 1.0)
            bpy.ops.object.modifier_add(type='NODES')
            geomod = objs[0].modifiers[-1]
            geomod.node_group = vdm_loader
            bpy.ops.object.modifier_apply(modifier=geomod.name)

            # Remove temporary datas
            remove_datablock(bpy.data.node_groups, vdm_loader)
            remove_datablock(bpy.data.images, combined_vdm_image)

        else:
            temp_objs.extend(get_duplicated_mesh_objects(scene, objs, True))
            objs = temp_objs

    # Wireframe polygon mode also needs duplicated objects when applying subsurf
    elif (bprops.type == 'WIREFRAME' and not bprops.wireframe_triangulated and is_bl_newer_than(2, 81)
          and (bprops.subsurf_influence or bprops.use_baked_disp)):
        temp_objs.extend(get_duplicated_mesh_objects(scene, objs, True))
        objs = temp_objs

    # Join objects then extend with other objects
    elif bprops.type.startswith('OTHER_OBJECT_'):
        if len(objs) > 1:
            objs = [get_merged_mesh_objects(scene, objs)]
            temp_objs.extend(objs.copy())

        objs.extend(other_objs)

    # Curvature is read from the mesh data, so apply the modifiers first to
    # match the geometry and normals that get rendered
    elif bprops.type == 'CURVATURE' and any(m.show_render for ob in objs for m in ob.modifiers):
        temp_objs.extend([get_merged_mesh_objects(scene, objs, True)])
        objs = temp_objs

    # Join objects if the number of objects is higher than one
    elif not bprops.type.startswith('MULTIRES_') and bprops.type not in {'SELECTED_VERTICES'} and len(objs) > 1 and not is_join_objects_problematic(yp):
        temp_objs.extend([get_merged_mesh_objects(scene, objs, True)])
        objs = temp_objs

    # Per pixel curvature is measured per texel from the mesh edges, UDIM
    # tiles are not supported yet so they fall back to the per vertex method
    use_per_pixel = bprops.type == 'CURVATURE' and bprops.curvature_method == 'PER_PIXEL' and is_bl_newer_than(2, 83)
    if use_per_pixel and bprops.use_udim:
        print('INFO: Per Pixel curvature does not support UDIM yet, using the per vertex method')
        use_per_pixel = False

    # Compute the per vertex curvature
    if bprops.type == 'CURVATURE' and not use_per_pixel:
        for ob in objs:
            fill_curvature_vcol(ob, bprops.curvature_distance, TEMP_CURV_VCOL)

    fill_mode = 'FACE'
    obj_vertex_indices = {}
    if bprops.type == 'SELECTED_VERTICES':
        if bpy.context.tool_settings.mesh_select_mode[0] or bpy.context.tool_settings.mesh_select_mode[1]:
            fill_mode = 'VERTEX'

        if is_bl_newer_than(2, 80):
            if obj.mode == 'EDIT':
                edit_objs = [o for o in objs if o.mode == 'EDIT']
            else: edit_objs = objs
        else: edit_objs = [obj]

        for ob in edit_objs:
            mesh = ob.data

            if obj.mode == 'EDIT':
                bm = bmesh.from_edit_mesh(mesh)
            else:
                bm = bmesh.new()
                bm.from_mesh(mesh)

            bm.verts.ensure_lookup_table()
            #bm.edges.ensure_lookup_table()
            bm.faces.ensure_lookup_table()

            v_indices = []
            if fill_mode == 'FACE':
                for face in bm.faces:
                    if face.select:
                        v_indices.append(face.index)
                        #for loop in face.loops:
                        #    v_indices.append(loop.index)

            else:
                for vert in bm.verts:
                    if vert.select:
                        v_indices.append(vert.index)

            obj_vertex_indices[ob.name] = v_indices

        if obj.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode = 'OBJECT')
        for ob in objs:
            try:
                vcol = new_vertex_color(ob, TEMP_VCOL, color_fill=(0.0, 0.0, 0.0, 1.0))
                set_active_vertex_color(ob, vcol)
            except: pass
        bpy.ops.object.mode_set(mode = 'EDIT')
        bpy.ops.mesh.y_vcol_fill(color_option ='WHITE')
        bpy.ops.object.mode_set(mode = 'OBJECT')

    # Wireframe polygon mode uses a temporary uv with every face reset to the unit
    # square, plus one storing the face world size so the polygon borders can be
    # drawn in world units regardless of triangulation
    if bprops.type == 'WIREFRAME' and not bprops.wireframe_triangulated and is_bl_newer_than(2, 81):
        for ob in objs:

            # Apply subsurf/multires first so the polygons match the baked geometry
            if bprops.subsurf_influence or bprops.use_baked_disp:
                set_active_object(ob)
                need_to_be_applied_modifiers = []
                for m in ob.modifiers:
                    if m.type in {'SUBSURF', 'MULTIRES'} and m.render_levels > 0 and m.show_render:

                        # Apply the levels cycles renders with, since modifier apply uses the viewport levels
                        m.levels = m.render_levels

                        need_to_be_applied_modifiers.append(m)

                    # Also apply displace
                    if m.type == 'DISPLACE' and m.show_render:
                        need_to_be_applied_modifiers.append(m)

                # Apply shape keys and modifiers
                if any(need_to_be_applied_modifiers):
                    if ob.data.shape_keys:
                        if is_bl_newer_than(3, 3):
                            bpy.ops.object.shape_key_remove(all=True, apply_mix=True)
                        else: bpy.ops.object.shape_key_remove(all=True)

                    for m in need_to_be_applied_modifiers:
                        bpy.ops.object.modifier_apply(modifier=m.name)

            temp_uv = ob.data.uv_layers.new(name=TEMP_WIRE_UV)
            scale_uv = ob.data.uv_layers.new(name=TEMP_WIRE_SCALE_UV)
            if not temp_uv or not scale_uv: continue
            fill_wireframe_uvs(ob, temp_uv, scale_uv)

    # Get color alpha channel pair
    root_color_ch, root_alpha_ch = get_color_alpha_ch_pairs(yp)

    # Check if there's channel using alpha
    alpha_outp = None
    for c in yp.channels:
        if c.enable_alpha:
            alpha_outp = node.outputs.get(c.name + io_suffix['ALPHA'])
            if alpha_outp: break

    if not alpha_outp and root_alpha_ch:
        alpha_outp = node.outputs.get(root_alpha_ch.name)

    # Prepare bake settings
    if bprops.type == 'AO':
        alpha_used = True if alpha_outp else False
        if not alpha_used:
            # Check if there is a material that uses alpha
            for m in get_scene_materials():
                otp = get_material_output(m)
                if not otp: continue

                # Check for principled bsdf
                bsd = get_closest_bsdf_backward(otp, valid_types=['BSDF_PRINCIPLED'])
                if bsd:
                    alpha_inp = bsd.inputs.get('Alpha')
                    if alpha_inp and len(alpha_inp.links) > 0:
                        alpha_used = True
                        break

                # Check for transparent bsdf
                if not alpha_used:
                    bsd = get_closest_bsdf_backward(otp, valid_types=['BSDF_TRANSPARENT'])
                    if bsd:
                        alpha_used = True
                        break

                if alpha_used: break

        if alpha_used:
            # If there's alpha channel use standard AO bake, which has lesser quality denoising
            bake_type = 'AO'
        else: 
            # When there is no alpha channel use combined render bake, which has better denoising
            bake_type = 'COMBINED'
    elif bprops.type == 'MULTIRES_NORMAL':
        bake_type = 'NORMALS'
    elif bprops.type == 'MULTIRES_DISPLACEMENT':
        bake_type = 'DISPLACEMENT'
    elif bprops.type in {'OTHER_OBJECT_NORMAL', 'OBJECT_SPACE_NORMAL', 'BEVEL_NORMAL'}:
        bake_type = 'NORMAL'
    else: 
        bake_type = 'EMIT'

    # If use only local, hide other objects
    hide_other_objs = bprops.type not in {'AO', 'THICKNESS'} or bprops.only_local

    # Fit tilesize to bake resolution if samples is equal 1
    if bprops.samples <= 1:
        tile_x = width
        tile_y = height
    else:
        tile_x = 256
        tile_y = 256

    if bprops.bake_device == 'OSL':
        bake_device = 'CPU'
        use_osl = True
    else:
        bake_device = bprops.bake_device
        use_osl = False

    prepare_bake_settings(
        book, objs, yp, samples=bprops.samples, margin=bprops.margin, 
        uv_map=bprops.uv_map, bake_type=bake_type, #disable_problematic_modifiers=True, 
        bake_device=bake_device, hide_other_objs=hide_other_objs, 
        bake_from_multires=bprops.type.startswith('MULTIRES_'), tile_x = tile_x, tile_y = tile_y, 
        use_selected_to_active=bprops.type.startswith('OTHER_OBJECT_'),
        max_ray_distance=bprops.max_ray_distance, cage_extrusion=bprops.cage_extrusion,
        source_objs=other_objs, use_denoising=False, margin_type=bprops.margin_type,
        use_cage = bprops.use_cage, cage_object_name = bprops.cage_object_name,
        normal_space = 'TANGENT' if bprops.type != 'OBJECT_SPACE_NORMAL' else 'OBJECT',
        use_osl = use_osl
    )
    # Set multires level
    #ori_multires_levels = {}
    if bprops.type.startswith('MULTIRES_'): #or bprops.type == 'AO':
        for ob in objs:
            mod = get_multires_modifier(ob)

            #mod.render_levels = mod.total_levels
            if mod and bprops.type.startswith('MULTIRES_'):
                mod.render_levels = bprops.multires_base
                mod.levels = bprops.multires_base

            #ori_multires_levels[ob.name] = mod.render_levels

    # Setup for cavity
    if bprops.type == 'CAVITY':

        tt = time.time()
        print('BAKE TO LAYER: Applying subsurf/multires for Cavity bake...')

        # Set vertex color for cavity
        for ob in objs:

            set_active_object(ob)

            if bprops.subsurf_influence or bprops.use_baked_disp:
                need_to_be_applied_modifiers = []
                for m in ob.modifiers:
                    if m.type in {'SUBSURF', 'MULTIRES'} and m.levels > 0 and m.show_viewport:

                        # Set multires to the highest level
                        if m.type == 'MULTIRES':
                            m.levels = m.total_levels

                        need_to_be_applied_modifiers.append(m)

                    # Also apply displace
                    if m.type == 'DISPLACE' and m.show_viewport:
                        need_to_be_applied_modifiers.append(m)

                # Apply shape keys and modifiers
                if any(need_to_be_applied_modifiers):
                    if ob.data.shape_keys:
                        if is_bl_newer_than(3, 3):
                            bpy.ops.object.shape_key_remove(all=True, apply_mix=True)
                        else: bpy.ops.object.shape_key_remove(all=True)

                    for m in need_to_be_applied_modifiers:
                        bpy.ops.object.modifier_apply(modifier=m.name)

            # Create new vertex color for dirt
            try:
                vcol = new_vertex_color(ob, TEMP_VCOL, color_fill=(1.0, 1.0, 1.0, 1.0))
                set_active_vertex_color(ob, vcol)
            except: pass

            bpy.ops.paint.vertex_color_dirt(dirt_angle=math.pi / 2)

        print('BAKE TO LAYER: Applying subsurf/multires is done in', '{:0.2f}'.format(time.time() - tt), 'seconds!')

    # Setup for flow
    if bprops.type == 'FLOW':
        bpy.ops.object.mode_set(mode = 'OBJECT')
        for ob in objs:
            uv_layers = get_uv_layers(ob)
            main_uv = uv_layers.get(bprops.uv_map)
            straight_uv = uv_layers.get(bprops.uv_map_1)

            if main_uv and straight_uv:
                flow_vcol = get_flow_vcol(ob, main_uv, straight_uv)

    # Check if doing actual flip normals operator is needed
    need_flip_normals = bprops.flip_normals and (bprops.type != 'AO' or alpha_outp or not is_bl_newer_than(2, 80))

    # Flip normals setup
    if need_flip_normals:
        for ob in objs:
            if ob in other_objs: continue
            flip_mesh_normals(ob)

    # More setup
    ori_mods = {}
    ori_viewport_mods = {}
    ori_mat_ids = {}
    ori_loop_locs = {}
    ori_multires_levels = {}

    # Do not disable modifiers for surface based bake types
    disable_problematic_modifiers = bprops.type not in {'CAVITY', 'POINTINESS', 'BEVEL_NORMAL', 'BEVEL_MASK'}

    for ob in objs:

        # Disable few modifiers
        ori_mods[ob.name] = [m.show_render for m in ob.modifiers]
        ori_viewport_mods[ob.name] = [m.show_viewport for m in ob.modifiers]
        if bprops.type.startswith('MULTIRES_'):
            mul = get_multires_modifier(ob)
            multires_index = 99
            if mul:
                for i, m in enumerate(ob.modifiers):
                    if m == mul: multires_index = i
                    if i > multires_index: 
                        m.show_render = False
                        m.show_viewport = False
        elif disable_problematic_modifiers and ob not in other_objs:
            for m in get_problematic_modifiers(ob):
                m.show_render = False

        if bprops.subsurf_influence and not bprops.use_baked_disp and not bprops.type.startswith('MULTIRES_'):
            for m in ob.modifiers:
                if m.type == 'MULTIRES':
                    ori_multires_levels[ob.name] = m.render_levels
                    m.render_levels = m.total_levels
                    break

        # NOTE: This code can freeze blender if there are too many polygons, but it's needed for Blender 2.83 and lower
        ori_mat_ids[ob.name] = []
        ori_loop_locs[ob.name] = []
        if not is_bl_newer_than(2, 90) and len(ob.data.materials) > 1:
            active_mat_id = [i for i, m in enumerate(ob.data.materials) if m == mat]
            if active_mat_id: active_mat_id = active_mat_id[0]
            else: continue

            # Get uv map
            uv_layers = get_uv_layers(ob)
            uvl = uv_layers.get(bprops.uv_map)

            for p in ob.data.polygons:

                # Set uv location to (0,0) if not using current material
                if uvl and not bprops.force_bake_all_polygons:
                    uv_locs = []
                    for li in p.loop_indices:
                        uv_locs.append(uvl.data[li].uv.copy())
                        if p.material_index != active_mat_id:
                            uvl.data[li].uv = Vector((0.0, 0.0))

                    ori_loop_locs[ob.name].append(uv_locs)

                # Need to assign all polygon to active material if there are multiple materials
                ori_mat_ids[ob.name].append(p.material_index)
                p.material_index = active_mat_id

    # Create bake nodes
    tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    bsdf = None
    map_range = None
    invert = None
    geometry = None
    vector_math = None
    vector_math_1 = None
    vector_math_2 = None
    uv_scale = None
    separate_xyz = None
    wire_min = None
    wire_border = None
    wire_extras = []
    contact_ao = None
    contact_mix = None
    curv_image = None
    curv_uv = None
    if bprops.type == 'BEVEL_NORMAL':
        bsdf = mat.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
    elif bprops.type == 'BEVEL_MASK':
        geometry = mat.node_tree.nodes.new('ShaderNodeNewGeometry')
        vector_math = mat.node_tree.nodes.new('ShaderNodeVectorMath')
        if bprops.edge_detect_method == 'CROSS':
            vector_math.operation = 'CROSS_PRODUCT'
            if is_bl_newer_than(2, 81):
                vector_math_1 = mat.node_tree.nodes.new('ShaderNodeVectorMath')
                vector_math_1.operation = 'LENGTH'
        else:
            vector_math.operation = 'DOT_PRODUCT'
            vector_math_1 = mat.node_tree.nodes.new('ShaderNodeMath')
            vector_math_1.operation = 'SUBTRACT'
            vector_math_1.inputs[0].default_value = 1.0

    if not bsdf:
        bsdf = mat.node_tree.nodes.new('ShaderNodeEmission')

    # Get output node and remember original bsdf input
    output = get_material_output(mat, create_one=True)
    ori_bsdf = output.inputs[0].links[0].from_socket

    if bprops.type == 'AO':
        # If there's alpha channel use standard AO bake, which has lesser quality denoising
        if alpha_outp:
            src = None

            if hasattr(scene.cycles, 'use_fast_gi'):
                scene.cycles.use_fast_gi = True

            if scene.world:
                scene.world.light_settings.distance = bprops.ao_distance
        # When there is no alpha channel use combined render bake, which has better denoising
        else:
            src = mat.node_tree.nodes.new('ShaderNodeAmbientOcclusion')

            if 'Distance' in src.inputs:
                src.inputs['Distance'].default_value = bprops.ao_distance

            # Links
            if not is_bl_newer_than(2, 80):
                mat.node_tree.links.new(src.outputs[0], output.inputs[0])
            else:
                mat.node_tree.links.new(src.outputs['AO'], bsdf.inputs[0])
                mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

                if bprops.flip_normals:
                    src.inside = True

    elif bprops.type == 'THICKNESS':
        src = mat.node_tree.nodes.new('ShaderNodeAmbientOcclusion')
        src.inside = True
        src.only_local = bprops.only_local
        src.inputs['Distance'].default_value = bprops.ao_distance

        # Invert the inside ambient occlusion to get the thickness
        invert = mat.node_tree.nodes.new('ShaderNodeMath')
        invert.operation = 'SUBTRACT'
        invert.inputs[0].default_value = 1.0

        mat.node_tree.links.new(src.outputs['AO'], invert.inputs[1])
        mat.node_tree.links.new(invert.outputs[0], bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'WIREFRAME':
        # Polygon mode draws the border distance on the temporary reset uv,
        # scaled by the face world size so the width is in world units
        if not bprops.wireframe_triangulated and is_bl_newer_than(2, 81):
            src = mat.node_tree.nodes.new('ShaderNodeUVMap')
            src.uv_map = TEMP_WIRE_UV

            uv_scale = mat.node_tree.nodes.new('ShaderNodeUVMap')
            uv_scale.uv_map = TEMP_WIRE_SCALE_UV

            vector_math = mat.node_tree.nodes.new('ShaderNodeVectorMath')
            vector_math.operation = 'SUBTRACT'
            vector_math.inputs[0].default_value = (1.0, 1.0, 1.0)

            vector_math_1 = mat.node_tree.nodes.new('ShaderNodeVectorMath')
            vector_math_1.operation = 'MINIMUM'

            vector_math_2 = mat.node_tree.nodes.new('ShaderNodeVectorMath')
            vector_math_2.operation = 'MULTIPLY'

            separate_xyz = mat.node_tree.nodes.new('ShaderNodeSeparateXYZ')

            wire_min = mat.node_tree.nodes.new('ShaderNodeMath')
            wire_min.operation = 'MINIMUM'

            wire_border = mat.node_tree.nodes.new('ShaderNodeMath')
            wire_border.operation = 'LESS_THAN'
            # The wireframe node's size is the distance from the edge, so match it
            wire_border.inputs[1].default_value = bprops.wireframe_size

            # A negated height marks triangles: restore it for the border
            # scale and use the sign to also draw their third edge, which
            # lies on the uv diagonal, as |u - v| * w * h / sqrt(w^2 + h^2)
            def wire_node(node_type, operation=None):
                nd = mat.node_tree.nodes.new(node_type)
                if operation: nd.operation = operation
                wire_extras.append(nd)
                return nd

            sep_scale = wire_node('ShaderNodeSeparateXYZ')
            h_abs = wire_node('ShaderNodeMath', 'ABSOLUTE')
            comb_scale = wire_node('ShaderNodeCombineXYZ')
            sep_uv = wire_node('ShaderNodeSeparateXYZ')
            d_sub = wire_node('ShaderNodeMath', 'SUBTRACT')
            d_abs = wire_node('ShaderNodeMath', 'ABSOLUTE')
            w_sq = wire_node('ShaderNodeMath', 'MULTIPLY')
            h_sq = wire_node('ShaderNodeMath', 'MULTIPLY')
            sq_sum = wire_node('ShaderNodeMath', 'ADD')
            hyp = wire_node('ShaderNodeMath', 'SQRT')
            w_h = wire_node('ShaderNodeMath', 'MULTIPLY')
            d_scale = wire_node('ShaderNodeMath', 'DIVIDE')
            d_dist = wire_node('ShaderNodeMath', 'MULTIPLY')
            is_quad = wire_node('ShaderNodeMath', 'GREATER_THAN')
            is_quad.inputs[1].default_value = 0.0
            quad_off = wire_node('ShaderNodeMath', 'MULTIPLY')
            quad_off.inputs[1].default_value = 100000.0
            d_gated = wire_node('ShaderNodeMath', 'ADD')
            wire_min_1 = wire_node('ShaderNodeMath', 'MINIMUM')

            mat.node_tree.links.new(src.outputs[0], vector_math.inputs[1])
            mat.node_tree.links.new(src.outputs[0], vector_math_1.inputs[0])
            mat.node_tree.links.new(vector_math.outputs[0], vector_math_1.inputs[1])
            mat.node_tree.links.new(vector_math_1.outputs[0], vector_math_2.inputs[0])
            mat.node_tree.links.new(uv_scale.outputs[0], sep_scale.inputs[0])
            mat.node_tree.links.new(sep_scale.outputs['Y'], h_abs.inputs[0])
            mat.node_tree.links.new(sep_scale.outputs['X'], comb_scale.inputs[0])
            mat.node_tree.links.new(h_abs.outputs[0], comb_scale.inputs[1])
            mat.node_tree.links.new(comb_scale.outputs[0], vector_math_2.inputs[1])
            mat.node_tree.links.new(vector_math_2.outputs[0], separate_xyz.inputs[0])
            mat.node_tree.links.new(separate_xyz.outputs['X'], wire_min.inputs[0])
            mat.node_tree.links.new(separate_xyz.outputs['Y'], wire_min.inputs[1])
            mat.node_tree.links.new(src.outputs[0], sep_uv.inputs[0])
            mat.node_tree.links.new(sep_uv.outputs['X'], d_sub.inputs[0])
            mat.node_tree.links.new(sep_uv.outputs['Y'], d_sub.inputs[1])
            mat.node_tree.links.new(d_sub.outputs[0], d_abs.inputs[0])
            mat.node_tree.links.new(sep_scale.outputs['X'], w_sq.inputs[0])
            mat.node_tree.links.new(sep_scale.outputs['X'], w_sq.inputs[1])
            mat.node_tree.links.new(h_abs.outputs[0], h_sq.inputs[0])
            mat.node_tree.links.new(h_abs.outputs[0], h_sq.inputs[1])
            mat.node_tree.links.new(w_sq.outputs[0], sq_sum.inputs[0])
            mat.node_tree.links.new(h_sq.outputs[0], sq_sum.inputs[1])
            mat.node_tree.links.new(sq_sum.outputs[0], hyp.inputs[0])
            mat.node_tree.links.new(sep_scale.outputs['X'], w_h.inputs[0])
            mat.node_tree.links.new(h_abs.outputs[0], w_h.inputs[1])
            mat.node_tree.links.new(w_h.outputs[0], d_scale.inputs[0])
            mat.node_tree.links.new(hyp.outputs[0], d_scale.inputs[1])
            mat.node_tree.links.new(d_abs.outputs[0], d_dist.inputs[0])
            mat.node_tree.links.new(d_scale.outputs[0], d_dist.inputs[1])
            mat.node_tree.links.new(sep_scale.outputs['Y'], is_quad.inputs[0])
            mat.node_tree.links.new(is_quad.outputs[0], quad_off.inputs[0])
            mat.node_tree.links.new(d_dist.outputs[0], d_gated.inputs[0])
            mat.node_tree.links.new(quad_off.outputs[0], d_gated.inputs[1])
            mat.node_tree.links.new(wire_min.outputs[0], wire_min_1.inputs[0])
            mat.node_tree.links.new(d_gated.outputs[0], wire_min_1.inputs[1])
            mat.node_tree.links.new(wire_min_1.outputs[0], wire_border.inputs[0])
            mat.node_tree.links.new(wire_border.outputs[0], bsdf.inputs[0])
        else:
            src = mat.node_tree.nodes.new('ShaderNodeWireframe')
            src.inputs[0].default_value = bprops.wireframe_size

            mat.node_tree.links.new(src.outputs[0], bsdf.inputs[0])

        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'POINTINESS':
        src = mat.node_tree.nodes.new('ShaderNodeNewGeometry')

        pointy = src.outputs['Pointiness']

        # Map range node
        if is_bl_newer_than(2, 83) and bprops.normalize:
            map_range = mat.node_tree.nodes.new('ShaderNodeMapRange')
            mat.node_tree.links.new(pointy, map_range.inputs[0])
            pointy = map_range.outputs[0]

        # Links
        mat.node_tree.links.new(pointy, bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'CAVITY':
        src = mat.node_tree.nodes.new('ShaderNodeGroup')
        src.node_tree = get_node_tree_lib(lib.CAVITY)

        # Set vcol
        vcol_node = src.node_tree.nodes.get('vcol')
        vcol_node.attribute_name = TEMP_VCOL

        mat.node_tree.links.new(src.outputs[0], bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'DUST':
        src = mat.node_tree.nodes.new('ShaderNodeGroup')
        src.node_tree = get_node_tree_lib(lib.DUST)

        mat.node_tree.links.new(src.outputs[0], bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'PAINT_BASE':
        src = mat.node_tree.nodes.new('ShaderNodeGroup')
        src.node_tree = get_node_tree_lib(lib.PAINT_BASE)

        mat.node_tree.links.new(src.outputs[0], bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'CURVATURE':
        if use_per_pixel:
            mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])
            curv_image = get_per_pixel_curvature_image(mat, tex, bsdf, objs, bprops.curvature_distance, width, height)

        if curv_image:
            # Bake the per texel curvature as is, it matches the bake texels
            src = mat.node_tree.nodes.new('ShaderNodeTexImage')
            src.image = curv_image
            src.interpolation = 'Closest'
            curv_uv = mat.node_tree.nodes.new('ShaderNodeUVMap')
            curv_uv.uv_map = bprops.uv_map
            mat.node_tree.links.new(curv_uv.outputs[0], src.inputs[0])
        else:
            if use_per_pixel:
                for ob in objs:
                    fill_curvature_vcol(ob, bprops.curvature_distance, TEMP_CURV_VCOL)

            # Bake the smooth interpolation of the per vertex curvature that
            # was computed into a temporary color attribute
            src = mat.node_tree.nodes.new('ShaderNodeAttribute')
            src.attribute_name = TEMP_CURV_VCOL

        # Disconnected pieces resting on the surface leave no shared edges
        # for the vertex pass to see, and vertices are too coarse to draw
        # their junction thinly, so a short ambient occlusion multiplies in
        # the per pixel contact shadow where another surface hangs within a
        # quarter of the distance
        contact_ao = mat.node_tree.nodes.new('ShaderNodeAmbientOcclusion')
        contact_ao.samples = 16
        contact_ao.only_local = True
        contact_ao.inputs['Distance'].default_value = bprops.curvature_distance * 0.25
        contact_mix = simple_new_mix_node(mat.node_tree)
        cmixcol0, cmixcol1, cmixout = get_mix_color_indices(contact_mix)
        contact_mix.blend_type = 'MULTIPLY'
        contact_mix.inputs[0].default_value = 1.0
        mat.node_tree.links.new(src.outputs['Color'], contact_mix.inputs[cmixcol0])
        mat.node_tree.links.new(contact_ao.outputs['Color'], contact_mix.inputs[cmixcol1])
        mat.node_tree.links.new(contact_mix.outputs[cmixout], bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'BEVEL_NORMAL':
        src = mat.node_tree.nodes.new('ShaderNodeBevel')

        src.samples = bprops.bevel_samples
        src.inputs[0].default_value = bprops.bevel_radius

        mat.node_tree.links.new(src.outputs[0], bsdf.inputs['Normal'])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'BEVEL_MASK':
        src = mat.node_tree.nodes.new('ShaderNodeBevel')

        src.samples = bprops.bevel_samples
        src.inputs[0].default_value = bprops.bevel_radius

        mat.node_tree.links.new(geometry.outputs['Normal'], vector_math.inputs[0])
        mat.node_tree.links.new(src.outputs[0], vector_math.inputs[1])
        #mat.node_tree.links.new(src.outputs[0], bsdf.inputs['Normal'])
        if bprops.edge_detect_method == 'CROSS':
            if is_bl_newer_than(2, 81):
                mat.node_tree.links.new(vector_math.outputs[0], vector_math_1.inputs[0])
                mat.node_tree.links.new(vector_math_1.outputs[1], bsdf.inputs[0])
            else:
                mat.node_tree.links.new(vector_math.outputs[1], bsdf.inputs[0])
        else:
            mat.node_tree.links.new(vector_math.outputs['Value'], vector_math_1.inputs[1])
            mat.node_tree.links.new(vector_math_1.outputs[0], bsdf.inputs[0])

        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'SELECTED_VERTICES':
        if is_bl_newer_than(2, 80):
            src = mat.node_tree.nodes.new('ShaderNodeVertexColor')
            src.layer_name = TEMP_VCOL
        else:
            src = mat.node_tree.nodes.new('ShaderNodeAttribute')
            src.attribute_name = TEMP_VCOL
        mat.node_tree.links.new(src.outputs[0], bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    elif bprops.type == 'FLOW':
        # Set vcol
        src = mat.node_tree.nodes.new('ShaderNodeAttribute')
        src.attribute_name = FLOW_VCOL

        mat.node_tree.links.new(src.outputs[0], bsdf.inputs[0])
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    else:
        src = None
        mat.node_tree.links.new(bsdf.outputs[0], output.inputs[0])

    # Get number of target images
    ch_ids = [0]
    
    # Other object channels related
    all_other_mats = []
    ori_from_nodes = {}
    ori_from_sockets = {}

    if bprops.type == 'OTHER_OBJECT_CHANNELS':
        ch_ids = [i for i, coo in enumerate(ch_other_objects) if len(coo) > 0]

        # Get all other materials
        for oo in other_objs:
            for m in oo.data.materials:
                if m == None or not is_mat_use_nodes(m): continue
                if m not in all_other_mats:
                    all_other_mats.append(m)

        # Remember original socket connected to outputs
        for m in all_other_mats:
            soc = None
            from_node = ''
            from_socket = ''
            mout = get_material_output(m)
            if mout: 
                for l in mout.inputs[0].links:
                    soc = l.from_socket
                    from_node = l.from_node.name
                    from_socket = l.from_socket.name

                # Create temporary emission
                temp_emi = m.node_tree.nodes.get(TEMP_EMISSION)
                if not temp_emi:
                    temp_emi = m.node_tree.nodes.new('ShaderNodeEmission')
                    temp_emi.name = TEMP_EMISSION
                    m.node_tree.links.new(temp_emi.outputs[0], mout.inputs[0])

            ori_from_nodes[m.name] = from_node
            ori_from_sockets[m.name] = from_socket

    elif bprops.type == 'OTHER_OBJECT_EMISSION':
        # Remember original socket connected to outputs
        for m in other_mats:
            soc = None
            from_node = ''
            from_socket = ''
            mout = get_material_output(m)
            if mout: 
                for l in mout.inputs[0].links:
                    soc = l.from_socket
                    from_node = l.from_node.name
                    from_socket = l.from_socket.name

                # Create temporary emission
                temp_emi = m.node_tree.nodes.get(TEMP_EMISSION)
                if not temp_emi:
                    temp_emi = m.node_tree.nodes.new('ShaderNodeEmission')
                    temp_emi.name = TEMP_EMISSION
                    m.node_tree.links.new(temp_emi.outputs[0], mout.inputs[0])

            ori_from_nodes[m.name] = from_node
            ori_from_sockets[m.name] = from_socket

    # Newly created layer index and image
    active_id = None
    image = None

    for idx in ch_ids:

        # Image name and colorspace
        image_name = bprops.name
        colorspace = get_srgb_name()

        if bprops.type == 'OTHER_OBJECT_EMISSION':

            # Set emission connection
            for i, m in enumerate(other_mats):
                default = other_defaults[i]
                socket = other_sockets[i]

                temp_emi = m.node_tree.nodes.get(TEMP_EMISSION)
                if not temp_emi: continue

                if default != None:
                    # Set default
                    if type(default) == float:
                        temp_emi.inputs[0].default_value = (default, default, default, 1.0)
                    else: temp_emi.inputs[0].default_value = (default[0], default[1], default[2], 1.0)

                elif socket:
                    m.node_tree.links.new(socket, temp_emi.inputs[0])

        elif bprops.type == 'OTHER_OBJECT_CHANNELS':

            root_ch = yp.channels[idx]
            image_name += ' ' + yp.channels[idx].name

            # Skip alpha channel since it will be included into color channel
            if idx > 0  and root_ch == root_alpha_ch:
                continue

            # Hide irrelevant objects
            for oo in other_objs:
                if oo not in ch_other_objects[idx]:
                    oo.hide_render = True
                else: oo.hide_render = False

            if root_ch.special_type == 'NORMAL':
                bake_type = 'NORMAL'

                # Set back original socket
                for m in all_other_mats:
                    mout = get_material_output(m)
                    if mout: 
                        nod = m.node_tree.nodes.get(ori_from_nodes[m.name])
                        if nod:
                            soc = nod.outputs.get(ori_from_sockets[m.name])
                            if soc: m.node_tree.links.new(soc, mout.inputs[0])

            else:
                bake_type = 'EMIT'

                # Set emission connection
                connected_mats = []
                for j, m in enumerate(ch_other_mats[idx]):
                    if m in connected_mats: continue
                    default = ch_other_defaults[idx][j]
                    default_weight = ch_other_default_weights[idx][j]
                    socket = ch_other_sockets[idx][j]

                    temp_emi = m.node_tree.nodes.get(TEMP_EMISSION)
                    if not temp_emi: continue

                    # Make sure temporary emission node is connected
                    if len(temp_emi.outputs[0].links) == 0:
                        mout = get_material_output(m)
                        m.node_tree.links.new(temp_emi.outputs[0], mout.inputs[0])

                    if default != None:
                        # Set default
                        if type(default) == float:
                            temp_emi.inputs[0].default_value = (default, default, default, 1.0)
                        else: temp_emi.inputs[0].default_value = (default[0], default[1], default[2], 1.0)

                        # Break link
                        for l in temp_emi.inputs[0].links:
                            m.node_tree.links.remove(l)
                    elif socket:
                        m.node_tree.links.new(socket, temp_emi.inputs[0])

                    # Set default weight
                    temp_emi.inputs[1].default_value = default_weight

                    connected_mats.append(m)

            colorspace = get_noncolor_name() if root_ch.colorspace == 'LINEAR' else get_srgb_name()

        elif bprops.type in {'BEVEL_NORMAL', 'MULTIRES_NORMAL', 'OTHER_OBJECT_NORMAL', 'OBJECT_SPACE_NORMAL'}:
            colorspace = get_noncolor_name()

        # Using float image will always make the image linear/non-color
        if bprops.hdr:
            colorspace = get_noncolor_name() 

        # Base color of baked image
        if bprops.type == 'AO':
            color = [1.0, 1.0, 1.0, 1.0] 
        elif bake_type in {'NORMAL', 'NORMALS'}:
            color = [0.5, 0.5, 1.0, 1.0] 
        elif bprops.type == 'FLOW':
            color = [0.5, 0.5, 0.0, 1.0]
        elif bprops.type in {'WIREFRAME', 'BEVEL_MASK'}:
            color = [0.0, 0.0, 0.0, 1.0]
        else:
            color = [0.5, 0.5, 0.5, 1.0]

        # Make image transparent if its baked from other objects
        if bprops.type.startswith('OTHER_OBJECT_NORMAL'):
            if bprops.use_transparent_for_missing_rays:
                color = [0.5, 0.5, 1.0, 0.0]
            else: color = [0.5, 0.5, 1.0, 1.0]
        elif bprops.type.startswith('OTHER_OBJECT_'):
            color = [0.0, 0.0, 0.0, 0.0]

        # New target image
        if bprops.use_udim:
            image = bpy.data.images.new(
                name=image_name, width=width, height=height, 
                alpha=True, float_buffer=bprops.hdr, tiled=True
            )

            # Fill tiles
            for tilenum in tilenums:
                UDIM.fill_tile(image, tilenum, color, width, height)
            UDIM.initial_pack_udim(image, color)

            # Remember base color
            image.yui.base_color = color
        else:
            image = bpy.data.images.new(
                name=image_name, width=width, height=height,
                alpha=True, float_buffer=bprops.hdr
            )

        image.generated_color = color
        image.colorspace_settings.name = colorspace

        # Set image filepath if overwrite image is found
        if do_overwrite:
            # Get overwrite image again to avoid pointer error
            overwrite_img = bpy.data.images.get(overwrite_image_name)
            #if idx == 0:
            if idx == min(ch_ids):
                if not overwrite_img.packed_file and overwrite_img.filepath != '':
                    image.filepath = overwrite_img.filepath
            else:
                layer = yp.layers[yp.active_layer_index]
                root_ch = yp.channels[idx]
                ch = layer.channels[idx]

                source = get_channel_source(ch, layer)

                if source and hasattr(source, 'image') and source.image and not source.image.packed_file and source.image.filepath != '':
                    image.filepath = source.image.filepath

        # Set bake image
        tex.image = image
        mat.node_tree.nodes.active = tex

        print('BAKE TO LAYER: Baking "'+image_name+'"...')

        # Bake!
        try:
            if bprops.type.startswith('MULTIRES_'):
                bpy.ops.object.bake_image()
            else:
                if bake_type != 'EMIT':
                    bpy.ops.object.bake(type=bake_type)
                else: bpy.ops.object.bake()
        except Exception as e:

            # Try to use CPU if GPU baking is failed
            if bprops.bake_device == 'GPU':
                print('EXCEPTIION: GPU baking failed! Trying to use CPU...')
                bprops.bake_device = 'CPU'
                scene.cycles.device = 'CPU'

                if bprops.type.startswith('MULTIRES_'):
                    bpy.ops.object.bake_image()
                else:
                    if bake_type != 'EMIT':
                        bpy.ops.object.bake(type=bake_type)
                    else: bpy.ops.object.bake()
            else:
                print('EXCEPTIION:', e)

        if use_fxaa: fxaa_image(image, False, bake_device=bake_device)

        # Curvature is always normalized so the result spans the full black to
        # white range. Stretching the pixels directly also covers rebakes onto
        # an image whose float setting no longer matches the operator. Per
        # pixel curvature is already stretched around mid grey
        if bprops.type == 'CURVATURE':
            if is_bl_newer_than(2, 83) and not curv_image:
                normalize_image_values(image)

        elif bprops.type == 'POINTINESS' and bprops.normalize and is_bl_newer_than(2, 83):
            # Check for highest and lowest value of the baked image
            min_val, max_val = get_image_minmax_value(image)

            # Set map range
            map_range.inputs[1].default_value = min_val
            map_range.inputs[2].default_value = max_val

            # Rebake the image again
            bpy.ops.object.bake(type='EMIT')

        # Bake other object alpha
        if bprops.type in {'OTHER_OBJECT_NORMAL', 'OTHER_OBJECT_CHANNELS', 'OTHER_OBJECT_EMISSION'}:
            
            alpha_found = False
            if bprops.type == 'OTHER_OBJECT_CHANNELS':

                # Check the need for alpha baking
                # NOTE: Only check for alpha with the main channel (commonly a color channel)
                if idx == min(ch_ids):
                    for j, m in enumerate(ch_other_mats[idx]):
                        alpha_default = ch_other_alpha_defaults[idx][j]
                        alpha_socket = ch_other_alpha_sockets[idx][j]

                        if alpha_socket or alpha_default != 1.0:
                            alpha_found = True
                            break

                # Set emission connection
                if alpha_found:
                    for j, m in enumerate(ch_other_mats[idx]):
                        alpha_default = ch_other_alpha_defaults[idx][j]
                        alpha_socket = ch_other_alpha_sockets[idx][j]

                        temp_emi = m.node_tree.nodes.get(TEMP_EMISSION)
                        if not temp_emi: continue

                        if alpha_socket:
                            m.node_tree.links.new(alpha_socket, temp_emi.inputs[0])

                        else:
                            # Set alpha_default
                            if type(alpha_default) == float:
                                temp_emi.inputs[0].default_value = (alpha_default, alpha_default, alpha_default, 1.0)
                            else: temp_emi.inputs[0].default_value = (alpha_default[0], alpha_default[1], alpha_default[2], 1.0)

                            # Break link
                            for l in temp_emi.inputs[0].links:
                                m.node_tree.links.remove(l)

            elif bprops.type == 'OTHER_OBJECT_EMISSION':

                # Check the need for alpha baking
                for i, m in enumerate(other_mats):
                    alpha_default = other_alpha_defaults[i]
                    alpha_socket = other_alpha_sockets[i]

                    if alpha_socket or alpha_default != 1.0:
                        alpha_found = True
                        break

                # Set emission connection
                if alpha_found:
                    for i, m in enumerate(other_mats):
                        alpha_default = other_alpha_defaults[i]
                        alpha_socket = other_alpha_sockets[i]

                        temp_emi = m.node_tree.nodes.get(TEMP_EMISSION)
                        if not temp_emi: continue

                        if alpha_socket:
                            m.node_tree.links.new(alpha_socket, temp_emi.inputs[0])

                        else: 
                            # Set alpha_default
                            if type(alpha_default) == float:
                                temp_emi.inputs[0].default_value = (alpha_default, alpha_default, alpha_default, 1.0)
                            else: temp_emi.inputs[0].default_value = (alpha_default[0], alpha_default[1], alpha_default[2], 1.0)

                            # Break link
                            for l in temp_emi.inputs[0].links:
                                m.node_tree.links.remove(l)

            else:
                alpha_found = bprops.use_transparent_for_missing_rays

            if alpha_found:

                temp_img = image.copy()
                temp_img.colorspace_settings.name = get_noncolor_name()
                tex.image = temp_img

                # Set temp filepath
                if image.source == 'TILED':
                    temp_img.name = '__TEMP__'
                    UDIM.initial_pack_udim(temp_img)

                # Need to use clear so there's alpha on the baked image
                scene.render.bake.use_clear = True

                # Bake emit can will create alpha image
                bpy.ops.object.bake(type='EMIT')

                # Set tile pixels
                for tilenum in tilenums:

                    # Swap tile
                    if tilenum != 1001:
                        UDIM.swap_tile(image, 1001, tilenum)
                        UDIM.swap_tile(temp_img, 1001, tilenum)

                    # Copy alpha to RGB channel, so it can be fxaa-ed
                    if bprops.type == 'OTHER_OBJECT_NORMAL':
                        copy_image_channel_pixels(temp_img, temp_img, 3, 0)

                    # FXAA alpha
                    fxaa_image(temp_img, False, bake_device, first_tile_only=True)

                    # Copy alpha to actual image
                    copy_image_channel_pixels(temp_img, image, 0, 3)

                    # Swap tile again to recover
                    if tilenum != 1001:
                        UDIM.swap_tile(image, 1001, tilenum)
                        UDIM.swap_tile(temp_img, 1001, tilenum)

                # Remove temp image
                remove_datablock(bpy.data.images, temp_img, user=tex, user_prop='image')

        # HACK: On Blender 4.5, tex node can be mistakenly use previous index image as current one when resize_image is called
        # Set the tex node image to None before resize_image can resolve this
        tex.image = None

        # Back to original size if using SSAA
        if use_ssaa:
            image, temp_segment = resize_image(
                image, bprops.width, bprops.height, image.colorspace_settings.name,
                alpha_aware=True, bake_device=bake_device
            )

        # Denoise AO image
        if use_denoise:
            image = denoise_image(image)

        new_segment_created = False

        if bprops.use_image_atlas:

            need_to_create_new_segment = False
            if segment:
                ia_image = segment.id_data
                if bprops.use_udim:
                    need_to_create_new_segment = ia_image.is_float != bprops.hdr
                    if need_to_create_new_segment:
                        UDIM.remove_udim_atlas_segment_by_name(ia_image, segment.name, yp)
                else:
                    need_to_create_new_segment = bprops.width != segment.width or bprops.height != segment.height or ia_image.is_float != bprops.hdr
                    if need_to_create_new_segment:
                        segment.unused = True

            if not segment or need_to_create_new_segment:

                if bprops.use_udim:
                    segment = UDIM.get_set_udim_atlas_segment(
                        tilenums, color=(0, 0, 0, 0), colorspace=get_srgb_name(), hdr=bprops.hdr, yp=yp
                    )
                else:
                    # Clearing unused image atlas segments
                    img_atlas = ImageAtlas.check_need_of_erasing_segments(yp, 'TRANSPARENT', bprops.width, bprops.height, bprops.hdr)
                    if img_atlas: ImageAtlas.clear_unused_segments(img_atlas.yia)

                    segment = ImageAtlas.get_set_image_atlas_segment(
                        bprops.width, bprops.height, 'TRANSPARENT', bprops.hdr, yp=yp
                    )

                new_segment_created = True

            ia_image = segment.id_data

            # Set baked image to segment
            if bprops.use_udim:
                offset = get_udim_segment_mapping_offset(segment) * 10
                copy_dict = {}
                for tilenum in tilenums:
                    copy_dict[tilenum] = tilenum + offset
                UDIM.copy_tiles(image, ia_image, copy_dict)
            else: copy_image_pixels(image, ia_image, segment)
            temp_img = image
            image = ia_image

            # Remove original baked image
            remove_datablock(bpy.data.images, temp_img)

        # Index 0 is the main image
        if idx == min(ch_ids):
            if do_overwrite:

                # Get overwrite image again to avoid pointer error
                overwrite_img = bpy.data.images.get(overwrite_image_name)

                # Check if overwrite_img is saved to disk
                overwrite_on_disk = overwrite_img.packed_file == None and overwrite_img.filepath != ''

                active_id = yp.active_layer_index

                if overwrite_img != image:
                    if segment and not bprops.use_image_atlas:
                        entities = ImageAtlas.replace_segment_with_image(yp, segment, image)
                        segment = None
                    else: entities = replace_image(overwrite_img, image, yp, bprops.uv_map)
                elif segment: entities = ImageAtlas.get_entities_with_specific_segment(yp, segment)
                else: entities = get_entities_with_specific_image(yp, image)

                # Remove packed file if it's actually from disk
                if overwrite_on_disk and image.packed_file:
                    image.unpack(method='REMOVE')

                for ent in entities:
                    if new_segment_created:
                        ent.segment_name = segment.name
                        ImageAtlas.set_segment_mapping(ent, segment, image)

                    if ent.uv_name != bprops.uv_map:
                        ent.uv_name = bprops.uv_map

                    if bprops.type == 'AO' and ent.type == 'AO':
                        set_entity_prop_value(ent, 'ao_distance', bprops.ao_distance)
                    elif bprops.type == 'BEVEL_MASK' and ent.type == 'EDGE_DETECT':
                        set_entity_prop_value(ent, 'edge_detect_radius', bprops.bevel_radius)
                        ent.edge_detect_method = bprops.edge_detect_method

                    # Update normal_proc uv
                    m = re.match(r'^yp\.layers\[(\d+)\]$', ent.path_from_id())
                    if m:
                        normal_ch = get_normal_channel(ent)
                        if normal_ch:
                            etree = get_tree(ent)
                            if etree:
                                normal_proc = etree.nodes.get(normal_ch.normal_proc)
                                if normal_proc and normal_proc.type == 'NORMAL_MAP':
                                    normal_proc.uv_map = bprops.uv_map

                if bprops.target_type == 'LAYER':
                    layer_ids = [i for i, l in enumerate(yp.layers) if l in entities]
                    if entities and yp.active_layer_index not in layer_ids:
                        active_id = layer_ids[0]

                    # Refresh uv
                    refresh_temp_uv(bpy.context.object, yp.layers[active_id])

                    # Refresh Neighbor UV resolution
                    set_uv_neighbor_resolution(yp.layers[active_id])

                elif bprops.target_type == 'MASK':
                    masks = []
                    for l in yp.layers:
                        masks.extend([m for m in l.masks if m in entities])
                    if masks: 
                        masks[0].active_edit = True

                        # Refresh uv
                        refresh_temp_uv(bpy.context.object, masks[0])

                        # Refresh Neighbor UV resolution
                        set_uv_neighbor_resolution(masks[0])

            elif bprops.target_type == 'LAYER':

                layer_name = image.name if not bprops.use_image_atlas else bprops.name

                if bprops.use_image_atlas:
                    layer_name = get_unique_name(layer_name, yp.layers)

                yp.halt_update = True
                layer = layer_common.add_new_layer(
                    group_tree=node.node_tree, layer_name=layer_name,
                    layer_type='IMAGE', channel_idx=channel_idx,
                    blend_type=bprops.blend_type, normal_blend_type=bprops.normal_blend_type,
                    normal_map_type=bprops['normal_map_type'], texcoord_type='UV',
                    uv_name=bprops.uv_map, image=image, vcol=None, segment=segment,
                    interpolation = bprops.interpolation,
                    normal_space = 'OBJECT' if bprops.type == 'OBJECT_SPACE_NORMAL' else 'TANGENT',
                    height_blend_type = bprops.height_blend_type
                )
                yp.halt_update = False
                active_id = yp.active_layer_index

                if segment:
                    ImageAtlas.set_segment_mapping(layer, segment, image)

                # Refresh uv
                refresh_temp_uv(bpy.context.object, layer)

                # Refresh Neighbor UV resolution
                set_uv_neighbor_resolution(layer)


            else:
                active_layer = yp.layers[yp.active_layer_index]

                mask_name = image.name if not bprops.use_image_atlas else bprops.name

                if bprops.use_image_atlas:
                    mask_name = get_unique_name(mask_name, active_layer.masks)

                mask = mask_common.add_new_mask(
                    active_layer, mask_name, 'IMAGE', 'UV', bprops.uv_map,
                    image=image, vcol_name='', segment=segment
                )
                mask.active_edit = True

                reconnect_layer_nodes(active_layer)
                rearrange_layer_nodes(active_layer)

                active_id = yp.active_layer_index

                if segment:
                    ImageAtlas.set_segment_mapping(mask, segment, image)

                # Refresh uv
                refresh_temp_uv(bpy.context.object, mask)

                # Refresh Neighbor UV resolution
                set_uv_neighbor_resolution(mask)

        # Indices > 0 are for channel override images
        else:
            # Set images to channel override
            layer = yp.layers[yp.active_layer_index]
            root_ch = yp.channels[idx]
            ch = layer.channels[idx]
            if not ch.enable: ch.enable = True

            if not ch.override: ch.override = True
            if ch.override_type != 'IMAGE': ch.override_type = 'IMAGE'
            source = get_channel_source(ch, layer)

            # If image already exists on source
            old_image = None
            old_on_disk = False
            if source.image and image != source.image:
                old_image = source.image
                old_on_disk = old_image.packed_file == None and old_image.filepath != ''
                source_name = old_image.name
                current_name = image.name

                old_image.name = '_____temp'
                image.name = source_name
                old_image.name = current_name
                
            # Set image to source
            source.image = image
            source.interpolation = bprops.interpolation

            # Remove packed if replaced image is from disk
            if old_on_disk and image.packed_file:
                image.unpack(method='REMOVE')

            # Remove image if it's not used anymore
            if old_image: safe_remove_image(old_image)

        # Set bake info to image/segment
        bi = segment.bake_info if segment else image.y_bake_info

        if not bi.is_baked: bi.is_baked = True
        if bi.bake_type != bprops.type: bi.bake_type = bprops.type
        for attr in dir(bi):
            if attr.startswith('__'): continue
            if attr.startswith('bl_'): continue
            if attr in {'rna_type'}: continue
            try: setattr(bi, attr, bprops[attr])
            except: pass

        if other_objs:

            # Remember other objects to bake info
            for o in other_objs:
                if is_bl_newer_than(2, 79): 
                    oo_recorded = any([oo for oo in bi.other_objects if oo.object == o])
                else: oo_recorded = any([oo for oo in bi.other_objects if oo.object_name == o.name])

                if not oo_recorded:
                    oo = bi.other_objects.add()
                    if is_bl_newer_than(2, 79): 
                        oo.object = o
                    oo.object_name = o.name

            # Remove unused other objects on bake info
            for i, oo in reversed(list(enumerate(bi.other_objects))):
                if is_bl_newer_than(2, 79):
                    ooo = oo.object
                else: ooo = bpy.data.objects.get(oo.object_name)

                if ooo not in other_objs:
                    bi.other_objects.remove(i)

        if bprops.type == 'SELECTED_VERTICES':
            #fill_mode = 'FACE'
            #obj_vertex_indices = {}
            bi.selected_face_mode = True if fill_mode == 'FACE' else False

            # Clear selected objects first
            bi.selected_objects.clear()

            # Collect object to bake info
            for obj_name, v_indices in obj_vertex_indices.items():
                ob = bpy.data.objects.get(obj_name)
                bso = bi.selected_objects.add()
                if is_bl_newer_than(2, 79):
                    bso.object = ob
                bso.object_name = ob.name

                # Collect selected vertex data to bake info
                for vi in v_indices:
                    bvi = bso.selected_vertex_indices.add()
                    bvi.index = vi

    # Recover other yps
    if bprops.type in {'OTHER_OBJECT_CHANNELS', 'OTHER_OBJECT_EMISSION'}:

        mats = all_other_mats if bprops.type == 'OTHER_OBJECT_CHANNELS' else other_mats
        for m in mats:
            # Set back original socket
            mout = get_material_output(m)
            if mout: 
                nod = m.node_tree.nodes.get(ori_from_nodes[m.name])
                if nod:
                    soc = nod.outputs.get(ori_from_sockets[m.name])
                    if soc: m.node_tree.links.new(soc, mout.inputs[0])

            # Remove temp emission
            temp_emi = m.node_tree.nodes.get(TEMP_EMISSION)
            if temp_emi: m.node_tree.nodes.remove(temp_emi)

        # Recover other objects material settings
        recover_other_objs_channels(other_objs, ori_mat_no_nodes)

    # Remove temp bake nodes
    simple_remove_node(mat.node_tree, tex)
    simple_remove_node(mat.node_tree, bsdf)
    if src: simple_remove_node(mat.node_tree, src)
    if geometry: simple_remove_node(mat.node_tree, geometry)
    if map_range: simple_remove_node(mat.node_tree, map_range)
    if invert: simple_remove_node(mat.node_tree, invert)
    if vector_math: simple_remove_node(mat.node_tree, vector_math)
    if vector_math_1: simple_remove_node(mat.node_tree, vector_math_1)
    if vector_math_2: simple_remove_node(mat.node_tree, vector_math_2)
    if uv_scale: simple_remove_node(mat.node_tree, uv_scale)
    if separate_xyz: simple_remove_node(mat.node_tree, separate_xyz)
    if wire_min: simple_remove_node(mat.node_tree, wire_min)
    if wire_border: simple_remove_node(mat.node_tree, wire_border)
    for wn in wire_extras: simple_remove_node(mat.node_tree, wn)
    if contact_ao: simple_remove_node(mat.node_tree, contact_ao)
    if contact_mix: simple_remove_node(mat.node_tree, contact_mix)
    if curv_uv: simple_remove_node(mat.node_tree, curv_uv)

    # Recover original bsdf
    mat.node_tree.links.new(ori_bsdf, output.inputs[0])

    for ob in objs:
        # Recover modifiers
        for i, m in enumerate(ob.modifiers):
            #print(ob.name, i)
            if i >= len(ori_mods[ob.name]): break
            if ori_mods[ob.name][i] != m.show_render:
                m.show_render = ori_mods[ob.name][i]
            if i >= len(ori_viewport_mods[ob.name]): break
            if ori_viewport_mods[ob.name][i] != m.show_render:
                m.show_viewport = ori_viewport_mods[ob.name][i]

        # Recover multires levels
        for m in ob.modifiers:
            if m.type == 'MULTIRES' and ob.name in ori_multires_levels:
                m.render_levels = ori_multires_levels[ob.name]
                break

        # Recover material index
        if ori_mat_ids[ob.name]:
            for i, p in enumerate(ob.data.polygons):
                if ori_mat_ids[ob.name][i] != p.material_index:
                    p.material_index = ori_mat_ids[ob.name][i]

        if ori_loop_locs[ob.name]:

            # Get uv map
            uv_layers = get_uv_layers(ob)
            uvl = uv_layers.get(bprops.uv_map)

            # Recover uv locations
            if uvl:
                for i, p in enumerate(ob.data.polygons):
                    for j, li in enumerate(p.loop_indices):
                        uvl.data[li].uv = ori_loop_locs[ob.name][i][j]

        # Delete temp vcol
        vcols = get_vertex_colors(ob)
        if vcols:
            vcol = vcols.get(TEMP_VCOL)
            if vcol: vcols.remove(vcol)

        # Delete temp wireframe uvs
        temp_uv = ob.data.uv_layers.get(TEMP_WIRE_UV)
        if temp_uv: ob.data.uv_layers.remove(temp_uv)
        temp_uv = ob.data.uv_layers.get(TEMP_WIRE_SCALE_UV)
        if temp_uv: ob.data.uv_layers.remove(temp_uv)

    # Recover flip normals setup
    if need_flip_normals:
        for ob in objs:
            if ob in other_objs: continue
            flip_mesh_normals(ob)

    # Recover subdiv setup
    if height_root_ch and disp_setup_changes:
        displacement_common.disable_displacement_setup(mat, yp, objs, recover_original=True)

    # Remove temp curvature vcols
    if bprops.type == 'CURVATURE':
        for ob in objs:
            vcols = get_vertex_colors(ob)
            curv_vcol = vcols.get(TEMP_CURV_VCOL)
            if curv_vcol:
                vcols.remove(curv_vcol)

    # Remove flow vcols
    if bprops.type == 'FLOW':
        for ob in objs:
            vcols = get_vertex_colors(ob)
            flow_vcol = vcols.get(FLOW_VCOL)
            if flow_vcol:
                vcols.remove(flow_vcol)

    # Recover bake settings
    recover_bake_settings(book, yp, mat=mat)

    # Hide other objects after baking
    if is_bl_newer_than(2, 79) and bprops.type.startswith('OTHER_OBJECT_') and other_objs and bprops.hide_source_objects:
        for oo in other_objs:
            if is_bl_newer_than(2, 80):
                oo.hide_viewport = True
            else: set_object_hide(oo, True)
            oo.hide_render = True

    # Remove temporary objects
    if temp_objs:
        for o in temp_objs:
            remove_mesh_obj(o)

    # Remove instance temporary objects
    if instanced_temp_objs:
        for o in instanced_temp_objs:
            remove_datablock(bpy.data.objects, o)

    # Check linear nodes becuse sometimes bake results can be linear or srgb
    check_yp_linear_nodes(yp, reconnect=True)

    # Reconnect and rearrange nodes
    #reconnect_yp_layer_nodes(node.node_tree)
    reconnect_yp_nodes(node.node_tree)
    rearrange_yp_nodes(node.node_tree)

    # Refresh mapping and stuff
    #yp.active_layer_index = yp.active_layer_index

    time_elapsed = time.time() - T

    if image: print('BAKE TO LAYER: Baking', image.name, 'is done in', '{:0.2f}'.format(time_elapsed), 'seconds!')
    else: print('BAKE TO LAYER: No image created! Executed in', '{:0.2f}'.format(time_elapsed), 'seconds!')

    rdict['active_id'] = active_id
    rdict['image'] = image
    rdict['time_elapsed'] = time_elapsed

    return rdict

def put_image_to_image_atlas(yp, image, tilenums=[]):

    if image.source == 'TILED':
        segment = UDIM.get_set_udim_atlas_segment(
            tilenums, color=(0, 0, 0, 1), colorspace=get_noncolor_name(), hdr=image.is_float, yp=yp
        )
    else:
        # Clearing unused image atlas segments
        img_atlas = ImageAtlas.check_need_of_erasing_segments(yp, 'BLACK', image.size[0], image.size[1], image.is_float)
        if img_atlas: ImageAtlas.clear_unused_segments(img_atlas.yia)

        segment = ImageAtlas.get_set_image_atlas_segment(
            image.size[0], image.size[1], 'BLACK', image.is_float, yp=yp
        )

    ia_image = segment.id_data

    # Set baked image to segment
    if image.source == 'TILED':
        offset = get_udim_segment_mapping_offset(segment) * 10
        copy_dict = {}
        for tilenum in tilenums:
            copy_dict[tilenum] = tilenum + offset
        UDIM.copy_tiles(image, ia_image, copy_dict)
    else: copy_image_pixels(image, ia_image, segment)

    # Remove original baked image
    remove_datablock(bpy.data.images, image)

    return ia_image, segment

def bake_entity_as_image(entity, bprops, set_image_to_entity=False):

    rdict = {}
    rdict['message'] = ''

    yp = entity.id_data.yp
    mat = get_active_material()
    obj = bpy.context.object

    if not obj:
        rdict['message'] = "There's no active object!"
        return rdict

    if (hasattr(obj, 'hide_viewport') and obj.hide_viewport) or obj.hide_render:
        rdict['message'] = "Please unhide render and viewport of the active object!"
        return rdict

    objs = [obj] if is_object_bakeable(obj) else []
    if mat.users > 1:
        objs, _ = get_bakeable_objects_and_meshes(mat)

    if not objs:
        rdict['message'] = "No valid objects found to bake!"
        return rdict

    # Get tile numbers
    tilenums = [1001]
    if bprops.use_udim:
        tilenums = UDIM.get_tile_numbers(objs, bprops.uv_map)

    m1 = re.match(r'^yp\.layers\[(\d+)\]$', entity.path_from_id())
    m2 = re.match(r'^yp\.layers\[(\d+)\]\.masks\[(\d+)\]$', entity.path_from_id())

    ori_use_baked = False
    ori_enabled_mods = []

    #ori_enable_blur = False
    modifiers_disabled = False
    if m1: 
        layer = yp.layers[int(m1.group(1))]
        mask = None
        source_tree = get_source_tree(layer)
    elif m2: 
        layer = yp.layers[int(m2.group(1))]
        mask = layer.masks[int(m2.group(2))]
        source_tree = get_mask_tree(mask)

    else: 
        rdict['message'] = "Wrong entity!"
        return rdict

    # Disable use baked first
    if entity.use_baked: 
        ori_use_baked = True
        entity.use_baked = False

    # Setting image to entity will disable modifiers
    if set_image_to_entity:
        for mod in entity.modifiers:
            if mod.enable:
                ori_enabled_mods.append(mod)
                mod.enable = False
        modifiers_disabled = True
        #ori_enable_blur = entity.enable_blur_vector
        #entity.enable_blur_vector = False

    # Get existing baked image
    existing_image = None
    baked_source = source_tree.nodes.get(entity.baked_source)
    if baked_source: existing_image = baked_source.image

    # Remember things
    book = remember_before_bake(yp)

    # FXAA doesn't work with hdr image
    # FXAA also does not works well with baked image with alpha, so other object bake will use SSAA instead
    use_fxaa = not bprops.hdr and bprops.fxaa

    # Remember before doing preview
    ori_preview_mode = yp.preview_mode
    ori_preview_mode_type = yp.preview_mode_type
    ori_preview_mode_channel_index = yp.preview_mode_channel_index

    ori_layer_intensity_value = 1.0
    changed_layer_channel_index = -1
    ori_layer_channel_intensity_value = 1.0
    ori_layer_channel_blend_type = 'MIX'
    ori_layer_channel_override = None
    ori_layer_enable_masks = None

    # Make sure layer is enabled
    ori_layer_enable = layer.enable
    layer.enable = True
    layer_opacity = get_entity_prop_value(layer, 'intensity_value')
    if layer_opacity != 1.0:
        ori_layer_intensity_value = layer_opacity
        set_entity_prop_value(layer, 'intensity_value', 1.0)
    
    # Make sure layer is active one
    ori_layer_idx = yp.active_layer_index
    layer_idx = get_layer_index(layer)
    if yp.active_layer_index != layer_idx:
        yp.active_layer_index = layer_idx

    if mask: 
        # Set up active edit
        ori_mask_enable = mask.enable
        mask.enable = True
        mask.active_edit = True
    else:
        # Disable masks
        ori_layer_enable_masks = layer.enable_masks
        if layer.enable_masks:
            layer.enable_masks = False
        for m in layer.masks:
            if m.active_edit: m.active_edit = False

    # Preview setup
    if not yp.preview_mode: yp.preview_mode = True
    correct_type = 'SPECIFIC_MASK' if mask else 'LAYER'
    if yp.preview_mode_type != correct_type:
        yp.preview_mode_type = correct_type

    # Set active channel so preview will output right value
    for i, ch in enumerate(layer.channels):
        if mask:
            if ch.enable and mask.channels[i].enable:
                yp.preview_mode_channel_index = i
                break
        else:
            if ch.enable:
                yp.preview_mode_channel_index = i

                # Make sure intensity value is 1.0
                intensity_value = get_entity_prop_value(ch, 'intensity_value')
                if intensity_value != 1.0:
                    changed_layer_channel_index = i
                    ori_layer_channel_intensity_value = intensity_value
                    set_entity_prop_value(ch, 'intensity_value', 1.0)

                if ch.blend_type != 'MIX':
                    changed_layer_channel_index = i
                    ori_layer_channel_blend_type = ch.blend_type
                    ch.blend_type = 'MIX'

                if ch.override:
                    changed_layer_channel_index = i
                    ori_layer_channel_override = True
                    ch.override = False

                break

    # Modifier setups
    ori_mods = {}
    ori_viewport_mods = {}

    for obj in objs:

        # Disable few modifiers
        ori_mods[obj.name] = [m.show_render for m in obj.modifiers]
        ori_viewport_mods[obj.name] = [m.show_viewport for m in obj.modifiers]

        for m in get_problematic_modifiers(obj):
            m.show_render = False

    # Check AO's "Only Local" from source
    source = get_entity_source(entity)
    hide_other_objs = entity.type != 'AO' or source.only_local

    if bprops.bake_device == 'OSL':
        bake_device = 'CPU'
        use_osl = True
    else:
        bake_device = bprops.bake_device
        use_osl = False

    prepare_bake_settings(
        book, objs, yp, samples=bprops.samples, margin=bprops.margin, 
        uv_map=bprops.uv_map, bake_type='EMIT', bake_device=bake_device, 
        margin_type=bprops.margin_type, use_osl=use_osl, hide_other_objs=hide_other_objs,
    )

    # Create bake nodes
    tex = mat.node_tree.nodes.new('ShaderNodeTexImage')

    if mask:
        color = (0, 0, 0, 1)
        color_str = 'BLACK'
        # NOTE: Edge detect image on linear colorspace looks too dim
        if entity.type == 'EDGE_DETECT' and not bprops.hdr:
            colorspace = get_srgb_name()
        else: colorspace = get_noncolor_name()
    else: 
        color = (0, 0, 0, 0)
        color_str = 'TRANSPARENT'
        colorspace = get_noncolor_name() if bprops.hdr else get_srgb_name()

    # Use existing image colorspace if available, only for non HDR image
    if existing_image and not bprops.hdr:
        colorspace = existing_image.colorspace_settings.name

    # Create image
    if bprops.use_udim:
        image = bpy.data.images.new(
            name=bprops.name, width=bprops.width, height=bprops.height,
            alpha=True, float_buffer=bprops.hdr, tiled=True
        )

        # Fill tiles
        for tilenum in tilenums:
            UDIM.fill_tile(image, tilenum, color, bprops.width, bprops.height)
        UDIM.initial_pack_udim(image, color)

        # Remember base color
        image.yia.color = color_str
    else:
        image = bpy.data.images.new(
            name=bprops.name, width=bprops.width, height=bprops.height,
            alpha=True, float_buffer=bprops.hdr
        )

    image.generated_color = color
    image.colorspace_settings.name = colorspace

    # Set bake image
    tex.image = image
    mat.node_tree.nodes.active = tex

    # Bake!
    bpy.ops.object.bake()

    if bprops.blur: 
        samples = 4096 if is_bl_newer_than(3) else 128
        if bprops.blur_type == 'NOISE':
            noise_blur_image(image, False, bake_device=bake_device, factor=bprops.blur_factor, samples=samples)
        else: blur_image(image, filter_type=bprops.blur_type, size=bprops.blur_size)
    if bprops.denoise:
        denoise_image(image)
    if use_fxaa: fxaa_image(image, False, bake_device=bake_device)

    # Remove temp bake nodes
    simple_remove_node(mat.node_tree, tex, remove_data=False)

    # Recover bake settings
    recover_bake_settings(book, yp)

    # Recover modifiers
    for obj in objs:
        # Recover modifiers
        for i, m in enumerate(obj.modifiers):
            #print(obj.name, i)
            if i >= len(ori_mods[obj.name]): break
            if ori_mods[obj.name][i] != m.show_render:
                m.show_render = ori_mods[obj.name][i]
            if i >= len(ori_viewport_mods[obj.name]): break
            if ori_viewport_mods[obj.name][i] != m.show_render:
                m.show_viewport = ori_viewport_mods[obj.name][i]

    # Recover preview
    yp.preview_mode_channel_index = ori_preview_mode_channel_index
    if yp.preview_mode != ori_preview_mode:
        yp.preview_mode = ori_preview_mode
    if yp.preview_mode_type != ori_preview_mode_type:
        yp.preview_mode_type = ori_preview_mode_type

    if changed_layer_channel_index != -1:
        ch = layer.channels[changed_layer_channel_index]

        if ori_layer_channel_intensity_value != 1.0:
            set_entity_prop_value(ch, 'intensity_value', ori_layer_channel_intensity_value)

        if ori_layer_channel_blend_type != 'MIX':
            ch.blend_type = ori_layer_channel_blend_type

        if ori_layer_channel_override != None and ch.override != ori_layer_channel_override:
            ch.override = ori_layer_channel_override

    if ori_layer_intensity_value != 1.0:
        set_entity_prop_value(layer, 'intensity_value', ori_layer_intensity_value)

    if ori_layer_enable_masks != None and layer.enable_masks != ori_layer_enable_masks:
        layer.enable_masks = ori_layer_enable_masks

    if ori_layer_idx != yp.active_layer_index:
        yp.active_layer_index = ori_layer_idx

    if ori_layer_enable != layer.enable:
        layer.enable = ori_layer_enable

    if mask and ori_mask_enable != mask.enable:
        mask.enable = ori_mask_enable

    if modifiers_disabled:
        for mod in ori_enabled_mods:
            mod.enable = True

        #if ori_enable_blur:
        #    mask.enable_blur_vector = True

    if ori_use_baked:
        entity.use_baked = True

    # Set up image atlas segment
    segment = None
    if bprops.use_image_atlas:
        image, segment = put_image_to_image_atlas(yp, image, tilenums)

    if set_image_to_entity:

        layer_tree = get_tree(layer)
        if mask: source_tree = get_mask_tree(mask)
        else: source_tree = get_source_tree(layer)

        yp.halt_update = True

        # Set bake info to image/segment
        bi = segment.bake_info if segment else image.y_bake_info

        bi.is_baked = True
        bi.is_baked_entity = True
        bi.baked_entity_type = entity.type
        for attr in dir(bi):
            if attr.startswith('__'): continue
            if attr.startswith('bl_'): continue
            if attr in {'rna_type'}: continue
            try: setattr(bi, attr, bprops[attr])
            except: pass

        # Set bake type for some types
        if entity.type == 'EDGE_DETECT':
            bi.bake_type = 'BEVEL_MASK'
            bi.bevel_radius = get_entity_prop_value(entity, 'edge_detect_radius')
            bi.edge_detect_method = entity.edge_detect_method
        elif entity.type == 'AO':
            bi.bake_type = 'AO'
            bi.ao_distance = get_entity_prop_value(entity, 'ao_distance')
            bi.only_local = source.only_local

        # Get baked source
        overwrite_image = None
        baked_source = source_tree.nodes.get(entity.baked_source)
        if baked_source:
            overwrite_image = baked_source.image

            # Remove old segment
            if entity.baked_segment_name != '':
                if overwrite_image.yia.is_image_atlas:
                    old_segment = overwrite_image.yia.segments.get(entity.baked_segment_name)
                    old_segment.unused = True
                elif overwrite_image.yua.is_udim_atlas:
                    UDIM.remove_udim_atlas_segment_by_name(overwrite_image, entity.baked_segment_name, yp=yp)

                # Remove baked segment name
                entity.baked_segment_name = ''
        else:
            baked_source = new_node(source_tree, entity, 'baked_source', 'ShaderNodeTexImage', 'Baked Mask Source')

        # Set image to baked node
        if overwrite_image and not segment:
            replace_image(overwrite_image, image)
        else: baked_source.image = image

        height_ch = get_height_channel(layer)
        if height_ch and height_ch.enable:
            baked_source.interpolation = 'Cubic'

        # Set entity props
        entity.baked_uv_name = bprops.uv_map
        entity.use_baked = True

        yp.halt_update = False

        if segment:
            # Set up baked mapping
            mapping = check_new_node(layer_tree, entity, 'baked_mapping', 'ShaderNodeMapping', 'Baked Mapping')
            clear_mapping(entity, use_baked=True)
            ImageAtlas.set_segment_mapping(entity, segment, image, use_baked=True)

            # Set baked segment name to entity
            entity.baked_segment_name = segment.name
        else:
            remove_node(layer_tree, entity, 'baked_mapping')

        # Refresh uv
        refresh_temp_uv(bpy.context.object, entity)

        # Refresh Neighbor UV resolution
        set_uv_neighbor_resolution(entity)

        # Update global uv
        check_uv_nodes(yp)

        # Update layer tree inputs
        check_all_layer_channel_io_and_nodes(layer)
        check_start_end_root_ch_nodes(yp.id_data)

    rdict['image'] = image
    rdict['segment'] = segment

    return rdict

def rebake_baked_images(yp, specific_layers=[]):
    tt = time.time()
    print('INFO: Rebaking images is started...')

    entities, images, segment_names, segment_name_props = get_yp_entities_images_and_segments(yp, specific_layers=specific_layers)

    baked_counts = 0

    for i, image in enumerate(images):
        print('INFO: Rebaking image \''+image.name+'\'...')

        if image.yia.is_image_atlas:
            segment = image.yia.segments.get(segment_names[i])
        elif image.yua.is_udim_atlas: 
            segment = image.yua.segments.get(segment_names[i])
        else: segment = None

        if ((segment and segment.bake_info.is_baked and not segment.bake_info.is_baked_channel) or 
            (not segment and image.y_bake_info.is_baked and not image.y_bake_info.is_baked_channel)
            ):

            bi = image.y_bake_info if not segment else segment.bake_info

            # Skip outdated bake type
            if bi.bake_type == 'SELECTED_VERTICES':
                continue

            entity = entities[i][0]
            entity_path = entity.path_from_id()
            segment_name_prop = segment_name_props[i][0]

            m1 = re.match(r'^yp\.layers\[(\d+)\]$', entity_path)
            m2 = re.match(r'^yp\.layers\[(\d+)\]\.channels\[(\d+)\]$', entity_path)

            bake_properties = dotdict()
            for attr in dir(bi):
                if attr.startswith('__'): continue
                if attr.startswith('bl_'): continue
                if attr in {'rna_type'}: continue
                try: bake_properties[attr] = getattr(bi, attr)
                except: pass

            bake_properties.update({
                'type': bi.bake_type,
                'target_type': 'LAYER' if m1 or m2 else 'MASK',
                'name': image.name,
                'width': image.size[0] if not segment else segment.width,
                'height': image.size[1] if not segment else segment.height,
                'uv_map': entity.uv_name if not entity.use_baked else entity.baked_uv_name
            })

            # 'baked_segment_name' meant the entity is baked as image
            if segment_name_prop == 'baked_segment_name':
                bake_entity_as_image(entity, bprops=bake_properties, set_image_to_entity=True)
            else: bake_to_entity(bprops=bake_properties, overwrite_img=image, segment=segment)

            baked_counts += 1

    print('INFO: Rebaking images is done at ', '{:0.2f}'.format(time.time() - tt), 'seconds!')

    return baked_counts

def get_duplicated_mesh_objects(scene, objs, hide_original=False):
    tt = time.time()
    print('INFO: Duplicating mesh(es) for baking...')

    new_objs = []

    for obj in objs:
        if obj.type != 'MESH': continue
        new_obj = obj.copy()
        link_object(scene, new_obj)
        new_objs.append(new_obj)
        new_obj.data = new_obj.data.copy()

        # Hide render of original object
        if hide_original:
            obj.hide_render = True

    print('INFO: Duplicating mesh(es) is done in', '{:0.2f}'.format(time.time() - tt), 'seconds!')
    return new_objs

def get_merged_mesh_objects(scene, objs, hide_original=False, disable_problematic_modifiers=True):

    # Duplicate objects
    new_objs = get_duplicated_mesh_objects(scene, objs, hide_original)
    new_meshes = [obj.data for obj in new_objs]

    tt = time.time()
    print('INFO: Merging mesh(es) for baking...')

    # Check if any objects use geometry nodes to output uv
    any_uv_geonodes = False
    for obj in new_objs:
        if any(get_output_uv_names_from_geometry_nodes(obj)):
            any_uv_geonodes = True

    # Select objects
    try: bpy.ops.object.mode_set(mode = 'OBJECT')
    except: pass
    bpy.ops.object.select_all(action='DESELECT')

    max_levels = -1
    hi_obj = None
    for obj in new_objs:
        set_active_object(obj)
        set_object_select(obj, True)

        # Apply shape keys
        if obj.data.shape_keys:
            # Set active shape to make sure context will be correct
            if not obj.active_shape_key: obj.active_shape_key_index = 0
            if is_bl_newer_than(3, 3):
                bpy.ops.object.shape_key_remove(all=True, apply_mix=True)
            else: bpy.ops.object.shape_key_remove(all=True)

        # Apply modifiers
        mnames = [m.name for m in obj.modifiers]
        problematic_modifiers = get_problematic_modifiers(obj) if disable_problematic_modifiers else []

        # Get all uv output from geometry nodes
        geo_uv_names = get_output_uv_names_from_geometry_nodes(obj)

        for mname in mnames:

            m = obj.modifiers[mname]

            if m not in problematic_modifiers:
                if m.type == 'SUBSURF':
                    if m.render_levels > m.levels:
                        m.levels = m.render_levels
                elif m.type == 'MULTIRES':
                    if m.total_levels > m.levels:
                        m.levels = m.total_levels

                # Only apply modifier with show viewport on
                if m.show_viewport:
                    try:
                        bpy.ops.object.modifier_apply(modifier=m.name)
                        continue
                    except Exception as e: print(e)

            bpy.ops.object.modifier_remove(modifier=m.name)

        # HACK: Convert all geo uvs attribute to 2D vector 
        # This is needed since it always produce 3D vector in Blender 3.5
        # 3D vector can't produce correct tangent so smooth bump can't be baked
        for guv in geo_uv_names:
            for i, attr in enumerate(obj.data.attributes):
                if attr and attr.name == guv:
                    obj.data.attributes.active_index = i
                    bpy.ops.geometry.attribute_convert(domain='CORNER', data_type='FLOAT2')

        # HACK: Remove string attributes for Blender 5.1 since it can cause crash
        if is_bl_newer_than(5, 1) and not is_bl_newer_than(5, 2):
            for attr in reversed(obj.data.attributes):
                if attr.data_type == 'STRING':
                    obj.data.attributes.remove(attr)

    # Set first index as merged object
    merged_obj = new_objs[0]

    # Set active object
    set_active_object(merged_obj)
    if merged_obj.mode != 'OBJECT': bpy.ops.object.mode_set(mode='OBJECT')

    # Join
    bpy.ops.object.join()

    # Remove temp meshes
    for nm in new_meshes:
        if nm != merged_obj.data:
            remove_datablock(bpy.data.meshes, nm)

    print('INFO: Merging mesh(es) is done in', '{:0.2f}'.format(time.time() - tt), 'seconds!')
    return merged_obj

def resize_image(image, width, height, colorspace='Non-Color', samples=1, margin=0, segment=None, alpha_aware=True, yp=None, bake_device='CPU', specific_tile=0):

    T = time.time()
    image_name = image.name
    print('RESIZE IMAGE: Doing resize image pass on', image_name + '...')

    if image.source != 'TILED':
        if segment:
            ori_width = segment.width
            ori_height = segment.height
        else:
            ori_width = image.size[0]
            ori_height = image.size[1]

        if ori_width == width and ori_height == height:
            return image, segment

    book = remember_before_bake()

    if image.source == 'TILED':
        if specific_tile < 1001:
            tilenums = [tile.number for tile in image.tiles]
        else: tilenums = [specific_tile]
    else: tilenums = [1001]

    # Set active collection to be root collection
    if is_bl_newer_than(2, 80):
        ori_layer_collection = bpy.context.view_layer.active_layer_collection
        bpy.context.view_layer.active_layer_collection = bpy.context.view_layer.layer_collection

    # Create a plane for baking
    plane_obj = create_plane_object()
    prepare_bake_settings(book, [plane_obj], samples=samples, margin=margin, bake_device=bake_device)

    mat = bpy.data.materials.new('__TEMP__')
    if hasattr(mat, 'use_nodes'): mat.use_nodes = True
    plane_obj.active_material = mat

    output = get_material_output(mat, create_one=True)
    emi = mat.node_tree.nodes.new('ShaderNodeEmission')
    uv_map = mat.node_tree.nodes.new('ShaderNodeUVMap')
    #uv_map.uv_map = 'UVMap' # Will use active UV instead since every language has different default UV name
    target_tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    source_tex = mat.node_tree.nodes.new('ShaderNodeTexImage')
    source_tex.image = image

    if not is_bl_newer_than(2, 80) :
        if image.colorspace_settings.name == get_srgb_name():
            source_tex.color_space = 'COLOR'
        else: source_tex.color_space = 'NONE'

    straight_over = mat.node_tree.nodes.new('ShaderNodeGroup')
    straight_over.node_tree = get_node_tree_lib(lib.STRAIGHT_OVER)
    straight_over.inputs[1].default_value = 0.0

    # Connect nodes
    mat.node_tree.links.new(uv_map.outputs[0], source_tex.inputs[0])
    mat.node_tree.links.new(emi.outputs[0], output.inputs[0])
    mat.node_tree.nodes.active = target_tex

    new_segment = None

    for tilenum in tilenums:

        # Swap tile to 1001 to access the data
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

        if segment:
            new_segment = ImageAtlas.get_set_image_atlas_segment(
                width, height, image.yia.color, image.is_float, yp=yp
            )
            scaled_img = new_segment.id_data

            ori_start_x = segment.width * segment.tile_x
            ori_start_y = segment.height * segment.tile_y

            start_x = width * new_segment.tile_x
            start_y = height * new_segment.tile_y

            # If using image atlas, transform uv
            uv_layers = get_uv_layers(plane_obj)

            # Transform current uv using previous segment
            for i, d in enumerate(plane_obj.data.uv_layers.active.data):
                if i == 0: # Top right
                    d.uv.x = (ori_start_x + segment.width) / image.size[0]
                    d.uv.y = (ori_start_y + segment.height) / image.size[1]
                elif i == 1: # Top left
                    d.uv.x = ori_start_x / image.size[0]
                    d.uv.y = (ori_start_y + segment.height) / image.size[1]
                elif i == 2: # Bottom left
                    d.uv.x = ori_start_x / image.size[0]
                    d.uv.y = ori_start_y / image.size[1]
                elif i == 3: # Bottom right
                    d.uv.x = (ori_start_x + segment.width) / image.size[0]
                    d.uv.y = ori_start_y / image.size[1]

            # Create new uv and transform it using new segment
            temp_uv_layer = uv_layers.new(name='__TEMP')
            uv_layers.active = temp_uv_layer
            for i, d in enumerate(plane_obj.data.uv_layers.active.data):
                if i == 0: # Top right
                    d.uv.x = (start_x + width) / scaled_img.size[0]
                    d.uv.y = (start_y + height) / scaled_img.size[1]
                elif i == 1: # Top left
                    d.uv.x = start_x / scaled_img.size[0]
                    d.uv.y = (start_y + height) / scaled_img.size[1]
                elif i == 2: # Bottom left
                    d.uv.x = start_x / scaled_img.size[0]
                    d.uv.y = start_y / scaled_img.size[1]
                elif i == 3: # Bottom right
                    d.uv.x = (start_x + width) / scaled_img.size[0]
                    d.uv.y = start_y / scaled_img.size[1]

        else:
            scaled_img = bpy.data.images.new(
                name='__TEMP__', width=width, height=height,
                alpha=True, float_buffer=image.is_float
            )
            scaled_img.colorspace_settings.name = colorspace
            if image.filepath != '' and not image.packed_file:
                scaled_img.filepath = image.filepath

        # Reconnect bake setup nodes
        mat.node_tree.links.new(source_tex.outputs[0], straight_over.inputs[2])
        mat.node_tree.links.new(source_tex.outputs[1], straight_over.inputs[3])
        mat.node_tree.links.new(straight_over.outputs[0], emi.inputs[0])

        # Set image target
        target_tex.image = scaled_img

        # Bake
        print('RESIZE IMAGE: Baking resized image on', image_name + '...')
        bake_object_op()

        if alpha_aware:

            # Create alpha image as bake target
            alpha_img = bpy.data.images.new(
                name='__TEMP_ALPHA__', width=width, height=height,
                alpha=True, float_buffer=image.is_float
            )
            alpha_img.colorspace_settings.name = get_noncolor_name()

            # Retransform back uv
            if segment:
                for i, d in enumerate(plane_obj.data.uv_layers.active.data):
                    if i == 0: # Top right
                        d.uv.x = 1.0
                        d.uv.y = 1.0
                    elif i == 1: # Top left
                        d.uv.x = 0.0
                        d.uv.y = 1.0
                    elif i == 2: # Bottom left
                        d.uv.x = 0.0
                        d.uv.y = 0.0
                    elif i == 3: # Bottom right
                        d.uv.x = 1.0
                        d.uv.y = 0.0

            # Setup texture
            target_tex.image = alpha_img
            mat.node_tree.links.new(source_tex.outputs[1], emi.inputs[0])

            # Bake again!
            print('RESIZE IMAGE: Baking resized alpha on', image_name + '...')
            bake_object_op()

            if new_segment:
                copy_image_channel_pixels(alpha_img, scaled_img, 0, 3, new_segment)
            else: copy_image_channel_pixels(alpha_img, scaled_img, 0, 3, segment)

            # Remove alpha image
            remove_datablock(bpy.data.images, alpha_img)

        if image.source == 'TILED':
            # Resize tile first
            UDIM.fill_tile(image, 1001, image.generated_color, width, height)

            # Copy resized image to tile
            copy_image_pixels(scaled_img, image)

            remove_datablock(bpy.data.images, scaled_img)
        else:
            if not new_segment:
                # Replace original image to scaled image
                replace_image(image, scaled_img)
            image = scaled_img

        # Swap back the tile
        if tilenum != 1001:
            UDIM.swap_tile(image, 1001, tilenum)

    # Remove temp data
    if straight_over.node_tree.users == 1:
        remove_datablock(bpy.data.node_groups, straight_over.node_tree, user=straight_over, user_prop='node_tree')
    remove_datablock(bpy.data.materials, mat)
    remove_mesh_obj(plane_obj)

    # Recover settings
    recover_bake_settings(book)

    # Recover original active layer collection
    if is_bl_newer_than(2, 80):
        bpy.context.view_layer.active_layer_collection = ori_layer_collection

    print('RESIZE IMAGE:', image_name, 'Resize image is done in', '{:0.2f}'.format(time.time() - T), 'seconds!')

    return image, new_segment

def get_temp_default_material():
    mat = bpy.data.materials.get(TEMP_MATERIAL)

    if not mat: 
        mat = bpy.data.materials.new(TEMP_MATERIAL)
        if hasattr(mat, 'use_nodes'): mat.use_nodes = True

    return mat

def remove_temp_default_material():
    mat = bpy.data.materials.get(TEMP_MATERIAL)
    if mat: 
        remove_datablock(bpy.data.materials, mat)

def get_temp_emit_white_mat():
    mat = bpy.data.materials.get(TEMP_EMIT_WHITE)

    if not mat: 
        mat = bpy.data.materials.new(TEMP_EMIT_WHITE)
        if hasattr(mat, 'use_nodes'): mat.use_nodes = True

        # Create nodes
        output = get_material_output(mat, create_one=True)
        emi = mat.node_tree.nodes.new('ShaderNodeEmission')
        mat.node_tree.links.new(emi.outputs[0], output.inputs[0])

    return mat

def remove_temp_emit_white_mat():
    mat = bpy.data.materials.get(TEMP_EMIT_WHITE)
    if mat: 
        remove_datablock(bpy.data.materials, mat)

def get_output_uv_names_from_geometry_nodes(obj):
    if not is_bl_newer_than(3, 5): return []

    uv_layers = get_uv_layers(obj)
    uv_names = []
    
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group:
            outputs = get_tree_outputs(m.node_group)
            for outp in outputs:
                if ((is_bl_newer_than(4) and outp.socket_type == 'NodeSocketVector') or
                    (not is_bl_newer_than(4) and outp.type == 'VECTOR')):
                    if is_bl_newer_than(5, 2):
                        uv_name = getattr(m.properties.outputs, outp.identifier).attribute_name
                    else: uv_name = m[outp.identifier + '_attribute_name']
                    uv = uv_layers.get(uv_name)
                    if uv: uv_names.append(uv.name)

    return uv_names

#def update_bake_image_resolution(self, context):
#    pass

class BaseBakeProps():
    # Image related
    width : IntProperty(name='Width', default=1024, min=1, max=16384)
    height : IntProperty(name='Height', default=1024, min=1, max=16384)

    image_resolution : EnumProperty(
        name = 'Image Resolution',
        items = image_resolution_items,
        default = '1024'
        #update = update_bake_image_resolution
    )
    
    use_custom_resolution : BoolProperty(
        name = 'Custom Resolution',
        description = 'Use custom Resolution to adjust the width and height individually',
        default = False
    )

    samples : IntProperty(
        name = 'Bake Samples', 
        description = 'Bake Samples, more means less jagged on generated textures', 
        default=1, min=1
    )

    margin : IntProperty(
        name = 'Bake Margin',
        description = 'Bake margin in pixels',
        default = 5,
        subtype = 'PIXEL'
    )

    margin_type : EnumProperty(
        name = 'Margin Type',
        description = '',
        items = (
            ('ADJACENT_FACES', 'Adjacent Faces', 'Use pixels from adjacent faces across UV seams.'),
            ('EXTEND', 'Extend', 'Extend border pixels outwards')
        ),
        default = 'ADJACENT_FACES'
    )

    # Vertex color related

    vcol_data_type : EnumProperty(
        name = get_vertex_color_label()+' Data Type',
        description = get_vertex_color_label(10)+' data type',
        items = vcol_data_type_items,
        default = 'BYTE_COLOR'
    )

    vcol_domain : EnumProperty(
        name = get_vertex_color_label()+' Domain',
        description = get_vertex_color_label(10)+' domain',
        items = vcol_domain_items,
        default = 'CORNER'
    )

class BaseBakeOperator(BaseBakeProps):
    bake_device : EnumProperty(
        name = 'Bake Device',
        description = 'Device to use for baking',
        items = bake_device_items,
        default = 'CPU'
    )
    
    def invoke_operator(self, context):
        ypup = get_user_preferences()

        # Set up default bake device
        if ypup.default_bake_device != 'DEFAULT':
            self.bake_device = ypup.default_bake_device

        # Use user preference default image size
        if ypup.default_image_resolution == 'CUSTOM':
            self.use_custom_resolution = True
            self.width = self.height = ypup.default_new_image_size
        elif ypup.default_image_resolution != 'DEFAULT':
            self.image_resolution = ypup.default_image_resolution

    def check_operator(self, context):
        if not self.use_custom_resolution:
            self.height = self.width = int(self.image_resolution)

    def execute_operator_prep(self, context):
        if not self.is_cycles_exist(context): return False

        # Depsgraph update functions can cause crash or bake inconsistencies, so halt them before any baking operation
        wmyp = bpy.context.window_manager.ypprops
        wmyp.halt_last_object_update = True

        return True

    def execute_operator_recover(self, context):
        # Recover depsgraph update functions
        wmyp = bpy.context.window_manager.ypprops
        wmyp.halt_last_object_update = False

    def execute_operator_finished(self, context):
        self.execute_operator_recover(context)
        return {'FINISHED'}

    def execute_operator_cancelled(self, context):
        self.execute_operator_recover(context)
        return {'CANCELLED'}

    def is_cycles_exist(self, context):
        if not hasattr(context.scene, 'cycles'):
            self.report({'ERROR'}, "Cycles Render Engine need to be enabled in the user preferences!")
            return False
        return True
