"""Export the inspection graph as editable Draw.io XML, with no network calls."""

import xml.etree.ElementTree as ET


def drawio(inspection: dict) -> str:
    root = ET.Element("mxfile", {"compressed": "false"})
    page = ET.SubElement(root, "diagram", {"id": "project", "name": "Terraform source topology"})
    model = ET.SubElement(page, "mxGraphModel")
    cells = ET.SubElement(model, "root")
    ET.SubElement(cells, "mxCell", {"id": "0"})
    ET.SubElement(cells, "mxCell", {"id": "1", "parent": "0"})
    for index, node in enumerate(inspection["nodes"]):
        label = node["id"] + ("\n(symbolic)" if node["symbolic"] else "")
        cell = ET.SubElement(cells, "mxCell", {
            "id": node["id"], "value": label, "vertex": "1", "parent": "1",
            "style": "rounded=1;whiteSpace=wrap;html=0;fillColor=#f1f5ff;strokeColor=#64748b;",
        })
        ET.SubElement(cell, "mxGeometry", {"as": "geometry", "x": str(30 + index % 4 * 270),
                                           "y": str(30 + index // 4 * 120), "width": "240", "height": "70"})
    for index, edge in enumerate(inspection["edges"]):
        cell = ET.SubElement(cells, "mxCell", {
            "id": f"edge-{index}", "value": edge["kind"], "edge": "1", "parent": "1",
            "source": edge["source"], "target": edge["target"],
            "style": "edgeStyle=orthogonalEdgeStyle;dashed=1;endArrow=classic;html=0;",
        })
        ET.SubElement(cell, "mxGeometry", {"as": "geometry", "relative": "1"})
    return ET.tostring(root, encoding="unicode")
