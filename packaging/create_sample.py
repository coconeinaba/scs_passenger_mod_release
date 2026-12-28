"""Original CC0 geometric passenger. Writes PMX 2.0 without third-party assets."""
from __future__ import annotations

import math
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def create(path=None):
    path = Path(path or ROOT / "examples/simple_passenger.pmx")
    path.parent.mkdir(parents=True, exist_ok=True)
    bones = [("hips", (0, 10, 0), -1), ("spine", (0, 12, 0), 0),
             ("chest", (0, 14, 0), 1), ("head", (0, 16, 0), 2)]
    for side, sign in (("left", 1), ("right", -1)):
        start = len(bones)
        bones += [(side + "UpperLeg", (sign * 1.1, 10, 0), 0),
                  (side + "LowerLeg", (sign * 1.1, 5.5, 0), start),
                  (side + "Foot", (sign * 1.1, 0.8, 0), start + 1)]
        start = len(bones)
        bones += [(side + "UpperArm", (sign * 2.8, 14, 0), 2),
                  (side + "LowerArm", (sign * 5.5, 14, 0), start),
                  (side + "Hand", (sign * 8, 14, 0), start + 1)]
        hand = start + 2
        for finger, name in enumerate(("親指", "人指", "中指", "薬指", "小指")):
            parent = hand
            for joint in range(3):
                index = len(bones)
                bones.append((("左" if sign > 0 else "右") + name + str(joint + 1),
                              (sign * (8.8 + joint * .35), 14 + (finger - 2) * .15, -.4), parent))
                parent = index
    bones += [("sample_hair", (0, 17.4, .2), 3), ("sample_ears", (0, 17, 0), 3),
              ("sample_tail", (0, 10, 1), 0), ("sample_hat", (0, 18, 0), 3)]
    index = {name: n for n, (name, _, _) in enumerate(bones)}
    vertices, groups = [], []
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
             (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    def box(name, center, size, color):
        first = len(vertices)
        corners = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1),
                   (-1,-1,1), (1,-1,1), (1,1,1), (-1,1,1)]
        for corner in corners:
            co = tuple(center[i] + corner[i] * size[i] / 2 for i in range(3))
            vertices.append((co, tuple(c / math.sqrt(3) for c in corner), index[name]))
        triangles = []
        for a,b,c,d in faces:
            triangles += [(first+a, first+b, first+c), (first+a, first+c, first+d)]
        groups.append((name, color, triangles))
    box("hips", (0,10,0), (3.2,1.8,1.8), (.08,.24,.30,1))
    box("spine", (0,12,0), (3.4,2.2,1.8), (.05,.52,.58,1))
    box("chest", (0,14,0), (4.5,1.8,1.8), (.05,.52,.58,1))
    box("head", (0,16.8,0), (2.7,2.7,2.4), (.92,.72,.48,1))
    box("head", (0,16.7,-1.3), (.55,.65,.5), (.95,.78,.55,1))
    for x in (-.55,.55):
        box("head", (x,17.25,-1.22), (.27,.27,.12), (.04,.12,.18,1))
    for side, sign in (("left",1), ("right",-1)):
        box(side+"UpperLeg", (sign*1.1,7.8,0), (1.65,4.1,1.65), (.12,.31,.39,1))
        box(side+"LowerLeg", (sign*1.1,3.1,0), (1.4,4.1,1.4), (.12,.31,.39,1))
        box(side+"Foot", (sign*1.1,.65,-.6), (1.55,1.2,2.5), (.04,.12,.18,1))
        box(side+"UpperArm", (sign*4.2,14,0), (2.7,1.3,1.3), (.05,.52,.58,1))
        box(side+"LowerArm", (sign*6.7,14,0), (2.2,1.15,1.15), (.92,.72,.48,1))
        box(side+"Hand", (sign*8.5,14,0), (.9,1.1,.8), (.92,.72,.48,1))
    box("sample_hair", (0,18,.25), (2.8,.7,2.5), (.04,.13,.22,1))
    box("sample_ears", (-1.6,17,0), (.45,1.3,.8), (.95,.56,.18,1))
    box("sample_ears", (1.6,17,0), (.45,1.3,.8), (.95,.56,.18,1))
    box("sample_tail", (0,8.5,1.8), (.65,3,1.2), (.95,.56,.18,1))
    box("sample_hat", (0,18.7,0), (3.1,.7,2.8), (.95,.56,.18,1))
    def pack(fmt, *values):
        return struct.pack("<"+fmt, *values)
    def text(value):
        data = value.encode("utf-8")
        return pack("i", len(data)) + data
    with path.open("wb") as out:
        out.write(b"PMX " + pack("f",2.0) + bytes([8,1,0,4,1,1,1,1,1]))
        out.write(text("Simple Passenger") + text("Simple Passenger"))
        out.write(text("Original geometric sample by coconeinaba. CC0-1.0.") * 2)
        out.write(pack("i",len(vertices)))
        for co, normal, bone in vertices:
            out.write(pack("3f3f2fBb f",*co,*normal,0,0,0,bone,1))
        triangles = [triangle for _,_,group in groups for triangle in group]
        out.write(pack("i",len(triangles)*3))
        for triangle in triangles:
            out.write(pack("3I",*triangle))
        out.write(pack("i",0))
        out.write(pack("i",len(groups)))
        for n,(name,color,group) in enumerate(groups):
            out.write(text(name+str(n))*2)
            out.write(pack("4f3ff3fB4ffbbBBB",*color,0,0,0,0,.25,.25,.25,0x1F,0,0,0,0,0,-1,-1,0,1,0))
            out.write(text("CC0") + pack("i",len(group)*3))
        out.write(pack("i",len(bones)))
        for number,(name,position,parent) in enumerate(bones):
            child = next((i for i,(_,_,p) in enumerate(bones) if p == number), None)
            out.write(text(name)*2 + pack("3fbiH",*position,parent,0,0x1B if child is not None else 0x1A))
            if child is not None:
                out.write(pack("b",child))
            else:
                tail = (0,0,-1.4) if name.endswith("Foot") else (0,.5,0)
                out.write(pack("3f",*tail))
        # Morphs, display frames, rigid bodies, joints.
        out.write(pack("4i",0,0,0,0))
    return path


if __name__ == "__main__":
    print(create())
