"""Bone pose-channel deltas shared by preview, live editing and SCS output.

Imported only in Blender; the desktop state format remains plain JSON.
"""
import math

from mathutils import Euler, Matrix, Vector

from .state import (BONE_TRANSLATION_EPSILON as TRANSLATION_EPSILON,
                    BONE_ROTATION_EPSILON as ROTATION_EPSILON)


def snapshot(arm):
    return {bone.name: bone.matrix_basis.copy() for bone in arm.pose.bones}


def restore(arm, values):
    for bone in arm.pose.bones:
        if bone.name in values:
            bone.matrix_basis = Matrix(values[bone.name])


def delta(name, baseline, current):
    location, rotation, _scale = Matrix(current).decompose()
    base_location, base_rotation, _base_scale = Matrix(baseline).decompose()
    movement = location - base_location
    difference = base_rotation.inverted() @ rotation
    difference.normalize()
    if difference.w < 0:
        difference.negate()
    # Quaternion.angle loses tiny rotations through float32 acos rounding.
    angle = 2 * math.atan2(math.sqrt(sum(value * value for value in difference[1:])), abs(difference.w))
    if movement.length <= TRANSLATION_EPSILON and angle <= ROTATION_EPSILON:
        return None
    angles = difference.to_euler("XYZ") if angle > ROTATION_EPSILON else Euler((0, 0, 0), "XYZ")
    row = {"bone": name, **{axis: math.degrees(value) for axis, value in zip("xyz", angles)}}
    if movement.length > TRANSLATION_EPSILON:
        row["translation"] = dict(zip("xyz", map(float, movement)))
    return row


def corrected(baseline, row):
    location, rotation, scale = Matrix(baseline).decompose()
    location += Vector(tuple(float(row.get("translation", {}).get(axis, 0)) for axis in "xyz"))
    rotation = rotation @ Euler(tuple(math.radians(float(row.get(axis, 0)))
                                     for axis in "xyz"), "XYZ").to_quaternion()
    return Matrix.LocRotScale(location, rotation, scale)


def apply(arm, rows, baseline=None):
    baseline = baseline if baseline is not None else snapshot(arm)
    missing = []
    for row in rows:
        name = row.get("bone", "")
        bone = arm.pose.bones.get(name)
        if bone is None or name not in baseline:
            missing.append(name)
        else:
            bone.matrix_basis = corrected(baseline[name], row)
    return missing
