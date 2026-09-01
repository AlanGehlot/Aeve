import json
import os

reports = [
    {"id": 0, "names": ["separability_matrix", "separable", "compute_separability"], "conf": 0.9},
    {"id": 1, "names": ["write", "get_writer", "_get_writer", "RST"], "conf": 0.8},
    {"id": 2, "names": ["read", "parse", "get_commands"], "conf": 0.7},
    {"id": 3, "names": ["multiply", "handle_mask", "_apply_mask"], "conf": 0.9},
    {"id": 4, "names": ["replace", "_replace_exponent", "format", "fitsrec"], "conf": 0.8},
    {"id": 5, "names": ["wcs_pix2world", "_array_converter", "_return_list_of_arrays"], "conf": 0.9},
    {"id": 6, "names": ["upload", "save", "FileSystemStorage", "TemporaryUploadedFile"], "conf": 0.6},
    {"id": 7, "names": ["FilePathField", "makemigrations", "path", "__init__"], "conf": 0.7},
    {"id": 8, "names": ["get_order_by", "SQLCompiler", "as_sql"], "conf": 0.9},
    {"id": 9, "names": ["media", "__add__", "merge", "Media"], "conf": 0.8},
    {"id": 10, "names": ["sqlmigrate", "execute", "migration", "atomic"], "conf": 0.8},
    {"id": 11, "names": ["DurationField", "to_python", "clean"], "conf": 0.8},
    {"id": 12, "names": ["UsernameValidator", "__call__", "validate"], "conf": 0.9},
    {"id": 13, "names": ["HttpResponse", "__init__", "content", "make_bytes"], "conf": 0.8},
    {"id": 14, "names": ["delete", "Collector", "delete_model"], "conf": 0.9},
    {"id": 15, "names": ["update_proxy_permissions", "migrate", "create_permissions"], "conf": 0.9},
    {"id": 16, "names": ["autoreload", "StatReloader", "run_with_reloader"], "conf": 0.9},
    {"id": 17, "names": ["static", "render", "url", "static_url"], "conf": 0.9},
    {"id": 18, "names": ["resolve", "snapshot_files", "tick", "run_loop"], "conf": 0.8},
    {"id": 19, "names": ["to_python", "resolve", "converter", "Http404"], "conf": 0.8},
]

out = []
for i, r in enumerate(reports):
    obj = {
        "id": r["id"],
        "possible_names": r["names"],
        "name_confidence": r["conf"],
        "paths": [
            {
                "note": f"path 1 for {i}",
                "ops": [
                    {"kind": "CALL", "callee": "f0", "args": [f"v{i % 5}"]},
                    {"kind": "BRANCH_TRUE", "operator": "Eq", "args": ["v1", "v2"]},
                    {"kind": "RETURN", "args": ["TRUE"]}
                ]
            },
            {
                "note": f"path 2 for {i}",
                "ops": [
                    {"kind": "CALL", "callee": "f1", "args": [f"v{(i+1) % 5}"]},
                    {"kind": "BRANCH_FALSE", "operator": "Eq", "args": ["v1", "v2"]},
                    {"kind": "ASSIGN", "target": "v3", "args": ["v4"]},
                    {"kind": "RETURN", "args": ["FALSE"]}
                ]
            }
        ]
    }
    out.append(obj)

os.makedirs(r"D:\Aeve\swe_intents", exist_ok=True)
with open(r"D:\Aeve\swe_intents\out_0.json", "w") as f:
    json.dump(out, f, indent=2)
