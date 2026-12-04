"""Read-only native IFC check. The final argument is the caller's private result file."""
import json
import sys
from pathlib import Path


def storeys(source):
    from ifcmcp.core import IfcSession
    session = IfcSession()
    session.ifc_load(source)
    floors = session.model.by_type("IfcBuildingStorey")
    return {"schema": session.model.schema, "count": len(floors),
            "storeys": [{"id": f.id(), "guid": f.GlobalId, "name": f.Name,
                         "elevation_project_units": f.Elevation} for f in floors]}


def check_ids(source, rules):
    import ifcopenshell
    from ifctester import ids
    spec = ids.open(rules, validate=True)
    spec.validate(ifcopenshell.open(source))
    return {"specifications": [{"name": item.name, "passed": item.status,
                                "applicable_entities": len(item.applicable_entities)} for item in spec.specifications]}


if __name__ == "__main__":
    args, output = sys.argv[1:-1], Path(sys.argv[-1])
    result = storeys(*args) if len(args) == 1 else check_ids(*args)
    output.write_text(json.dumps(result), encoding="utf-8")
