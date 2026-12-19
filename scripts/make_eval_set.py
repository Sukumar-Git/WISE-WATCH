"""Build the 200-frame labelled test set used by the Accuracy check.

Labels come from PASCAL VOC 2007 *test* (people drew the boxes by hand; YOLO11 was trained on
COCO, never on these images). We keep the first 200 images, in file order, that contain at least
one person, bicycle, car, motorbike or bus, and copy them with their boxes to data/eval/voc200/.

Run once (needs VOCtest_06-Nov-2007.zip unpacked somewhere):
    python scripts/make_eval_set.py path/to/VOCdevkit/VOC2007
"""
import json
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

KEEP = {"person": "person", "bicycle": "bicycle", "car": "car", "motorbike": "motorcycle", "bus": "bus"}
N = 200


def main(voc: Path, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    frames = []
    for xml in sorted((voc / "Annotations").glob("*.xml")):
        root = ET.parse(xml).getroot()
        size = root.find("size")
        w, h = int(size.find("width").text), int(size.find("height").text)
        boxes = []
        for obj in root.findall("object"):
            name = obj.find("name").text.strip()
            if name not in KEEP:
                continue
            bb = obj.find("bndbox")
            x1, y1, x2, y2 = (float(bb.find(k).text) for k in ("xmin", "ymin", "xmax", "ymax"))
            boxes.append({"cls": KEEP[name], "box": [x1 - 1, y1 - 1, x2, y2],
                          "difficult": obj.find("difficult") is not None and obj.find("difficult").text == "1"})
        if not any(not b["difficult"] for b in boxes):
            continue
        name = xml.stem + ".jpg"
        shutil.copy(voc / "JPEGImages" / name, out / name)
        frames.append({"file": name, "width": w, "height": h, "boxes": boxes})
        if len(frames) == N:
            break
    meta = {"source": "PASCAL VOC 2007 test set (hand-drawn boxes), http://host.robots.ox.ac.uk/pascal/VOC/voc2007/",
            "rule": f"first {N} test images that contain a person, bicycle, car, motorbike or bus",
            "classes": sorted(set(KEEP.values())), "frames": frames}
    (out / "labels.json").write_text(json.dumps(meta, indent=1))
    n_boxes = sum(len(f["boxes"]) for f in frames)
    print(f"{len(frames)} frames, {n_boxes} labelled boxes -> {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(__file__).resolve().parent.parent / "data" / "eval" / "voc200")
