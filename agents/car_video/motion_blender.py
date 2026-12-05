"""Runs inside Blender: one slow camera move per photo, rendered as a short MP4.

    blender -b --factory-startup --python motion_blender.py -- job.json

job.json: {"fps", "shots": [{"photo", "depth", "out", "move", "seconds", "width", "height"}]}; each shot
renders at its own size, the photo's shape, so the whole car stays in view (owner, 2026-11-25).
Each photo becomes a relief: its depth map (a .npy array, near = 1, top row first) pushes near
points toward the camera, so a small camera move shows real parallax while every pixel stays the
photo. Moves are small on purpose; a big move would show the stretched edges behind the car.
"""

import json
import math
import sys

import bpy
import numpy as np
from mathutils import Vector

D = 10.0          # camera to photo plane
STRENGTH = 0.55   # how far near things come forward
GRID = 240        # mesh columns; rows follow the photo's shape
FIT_LENS = 90     # the plane just covers the frame at this lens
LENS = 100        # a little tighter, so edges never show while the camera moves
# move: (start, end) as (yaw degrees, dolly, rise), for a 3-second shot; shorter shots move less.
MOVES = {
    "orbit_r": ((-5, 0.0, 0), (5, 0.5, 0)),
    "orbit_l": ((5, 0.0, 0), (-5, 0.5, 0)),
    "push": ((0, 0.0, 0.1), (1.5, 1.2, -0.1)),
    "pull": ((-1.5, 1.2, -0.1), (0, 0.0, 0.1)),
    "rise": ((-2, 0.3, -0.12), (2, 0.6, 0.12)),
}


def reset(job, shot):
    seconds = shot["seconds"]
    bpy.ops.wm.read_factory_settings(use_empty=True)
    s = bpy.context.scene
    s.render.engine = "BLENDER_EEVEE"
    s.render.resolution_x, s.render.resolution_y = shot["width"], shot["height"]
    s.render.fps = job["fps"]
    s.frame_start, s.frame_end = 1, max(2, round(job["fps"] * seconds))
    s.view_settings.view_transform = "Standard"
    s.eevee.taa_render_samples = 8
    s.world = bpy.data.worlds.new("W")
    s.world.color = (0, 0, 0)
    s.render.image_settings.media_type = "VIDEO"   # Blender 5: before file_format
    s.render.image_settings.file_format = "FFMPEG"
    s.render.ffmpeg.format = "MPEG4"
    s.render.ffmpeg.codec = "H264"
    s.render.ffmpeg.constant_rate_factor = "PERC_LOSSLESS"
    return s


def relief(photo, depth_npy, res_x, res_y):
    img = bpy.data.images.load(photo)
    w, h = img.size
    dep = np.flipud(np.load(depth_npy).astype(np.float32))   # bottom row first, like the UVs
    dh, dw = dep.shape
    gw = GRID
    gh = max(2, round(GRID * h / w))
    d = dep[np.ix_(np.linspace(0, dh - 1, gh + 1).astype(int), np.linspace(0, dw - 1, gw + 1).astype(int))]
    k = np.ones(3) / 3   # soften hard edges so the background stretches less
    d = np.apply_along_axis(lambda r: np.convolve(r, k, "same"), 1, d)
    d = np.apply_along_axis(lambda c: np.convolve(c, k, "same"), 0, d)

    # What a 36 mm sensor sees at FIT_LENS (Blender fits the sensor to the longer side); cover it.
    seen = D * 36 / FIT_LENS
    seen_w, seen_h = (seen, seen * res_y / res_x) if res_x >= res_y else (seen * res_x / res_y, seen)
    plane_h = max(seen_h, seen_w * h / w)
    plane_w = plane_h * w / h
    U, V = np.meshgrid(np.linspace(0, 1, gw + 1), np.linspace(0, 1, gh + 1))
    f = 1.0 / (1.0 + STRENGTH * d)
    P = np.stack([(U - 0.5) * plane_w * f, (V - 0.5) * plane_h * f, -D * f], -1).reshape(-1, 3)

    me = bpy.data.meshes.new("relief")
    me.vertices.add(P.shape[0])
    me.vertices.foreach_set("co", P.ravel())
    idx = np.arange(P.shape[0]).reshape(gh + 1, gw + 1)
    quads = np.stack([idx[:-1, :-1], idx[:-1, 1:], idx[1:, 1:], idx[1:, :-1]], -1).reshape(-1, 4)
    me.loops.add(quads.size)
    me.loops.foreach_set("vertex_index", quads.ravel())
    me.polygons.add(len(quads))
    me.polygons.foreach_set("loop_start", np.arange(0, quads.size, 4))
    me.polygons.foreach_set("loop_total", np.full(len(quads), 4))
    uv = me.uv_layers.new()
    uv.data.foreach_set("uv", np.stack([U, V], -1).reshape(-1, 2)[quads.ravel()].ravel())
    me.update()
    ob = bpy.data.objects.new("relief", me)
    bpy.context.scene.collection.objects.link(ob)

    m = bpy.data.materials.new("photo")
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.extension = "EXTEND"
    nt.links.new(tex.outputs[0], em.inputs[0])
    nt.links.new(em.outputs[0], out.inputs[0])
    me.materials.append(m)
    return D / (1 + STRENGTH * float(np.percentile(d, 85)))   # the car's depth is the orbit pivot


def camera(scene, move, pivot_dist, seconds):
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    cam.data.lens = LENS
    scene.collection.objects.link(cam)
    scene.camera = cam
    pivot = Vector((0, 0, -pivot_dist))
    scale = min(1.3, seconds / 3.0)
    for frame, (yaw_deg, dolly, rise) in zip((scene.frame_start, scene.frame_end), MOVES[move]):
        yaw = math.radians(yaw_deg * scale)
        r = pivot_dist - dolly * scale
        cam.location = pivot + Vector((math.sin(yaw) * r, rise * scale, math.cos(yaw) * r))
        cam.rotation_euler = (0, yaw, 0)
        cam.keyframe_insert("location", frame=frame)
        cam.keyframe_insert("rotation_euler", frame=frame)
    for fc in cam.animation_data.action.layers[0].strips[0].channelbags[0].fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "SINE"
            kp.easing = "EASE_IN_OUT"


def main():
    job = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
    for shot in job["shots"]:
        scene = reset(job, shot)
        pivot = relief(shot["photo"], shot["depth"], shot["width"], shot["height"])
        camera(scene, shot["move"], pivot, shot["seconds"])
        scene.render.filepath = shot["out"]
        bpy.ops.render.render(animation=True)
        print("SHOT", shot["out"], flush=True)


main()
