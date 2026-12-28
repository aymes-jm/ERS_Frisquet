#!/usr/bin/env python3
"""Prépare app.py pour l'ESP32 en externalisant les chaînes non essentielles.

Sur ESP32, les littéraux de chaîne d'au moins 10 octets sont alloués comme
objets Python sur le tas GC ; avec la fragmentation du tas, cela réduit les
blocs contigus disponibles et peut déclencher une extension du tas GC vers le
tas IDF (WiFi/lwIP). Les messages et libellés peu fréquents sont donc stockés
dans /strings.bin (accédés à la demande par _S(index)), ce qui allège le tas
au démarrage sans changer le code source lisible du dépôt.
"""
import ast
import sys
from pathlib import Path

SLOT = 160
MIN_LEN = 10
HOT_FUNCTIONS = {
    "stream_data_json", "stream_history_json", "_mpc_params_stream",
    "_http_dispatch", "_http_static_plan", "_http_status_response",
    "_http_stream_header", "_parse_http_request", "load_config",
    "save_config", "_http_step_send", "_http_step_read", "_http_next_chunk",
    "_http_step_fin", "_http_begin_request", "handle_http", "_http_drop",
    "_json_str", "_fmt2", "_temp_unit_text", "_wind_dir_text", "_status_text",
    "_elapsed_text", "_next_cmd_text", "_model_text", "_estim_item_json",
    "_estim_json", "_utc_str_from_epoch", "_boot_log_stream", "_fmt_hm",
    "utc_now_str", "indoor_sensor_ok", "outdoor_sensor_ok",
    "current_day_night", "day_night_setpoint_for", "_http_static_reader",
    "_http_send_chunked_frame", "stream_mem_json",
}
HELPER = '''def _S(_i):
    _f = open("/strings.bin", "rb")
    try:
        _f.seek(_i * %d)
        _raw = _f.read(%d)
    finally:
        _f.close()
    _z = _raw.find(b"\\x00")
    if _z >= 0:
        _raw = _raw[:_z]
    return _raw.decode("utf-8")


''' % (SLOT, SLOT)


def build(app_path, out_src, out_bin):
    src = Path(app_path).read_text(encoding="utf-8")
    tree = ast.parse(src)
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr) and
                    isinstance(body[0].value, ast.Constant) and
                    isinstance(body[0].value.value, str)):
                docs.add(id(body[0].value))

    owner = {}

    def visit(node, fn=None, in_fstr=False):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn = node.name
        if isinstance(node, ast.JoinedStr):
            in_fstr = True
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and
                id(node) not in docs and not in_fstr):
            owner[id(node)] = fn
        for child in ast.iter_child_nodes(node):
            visit(child, fn, in_fstr)

    visit(tree)
    selected = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and
                id(node) in owner and owner[id(node)] is not None and
                owner[id(node)] not in HOT_FUNCTIONS):
            data = node.value.encode("utf-8")
            if MIN_LEN <= len(data) <= SLOT:
                selected.append(node)

    lines = src.splitlines(True)
    starts = []
    total = 0
    for line in lines:
        starts.append(total)
        total += len(line)

    def char_offset(lineno, byte_col):
        line = lines[lineno - 1]
        prefix = line.encode("utf-8")[:byte_col].decode("utf-8")
        return starts[lineno - 1] + len(prefix)

    # attribue un index par ordre d'apparition
    selected.sort(key=lambda n: (n.lineno, n.col_offset))
    records = []
    spans = []
    for idx, node in enumerate(selected):
        data = node.value.encode("utf-8")
        records.append(data + b"\x00" * (SLOT - len(data)))
        a = char_offset(node.lineno, node.col_offset)
        b = char_offset(node.end_lineno, node.end_col_offset)
        spans.append((a, b, _S_call(idx)))
    # remplace en partant de la fin
    out = src
    for a, b, rep in sorted(spans, reverse=True):
        out = out[:a] + rep + out[b:]

    # insère le helper après le docstring de module (ou au début)
    tree2 = ast.parse(out)
    insert_after = 0
    if tree2.body and isinstance(tree2.body[0], ast.Expr) and isinstance(
            tree2.body[0].value, ast.Constant) and isinstance(
            tree2.body[0].value.value, str):
        insert_after = tree2.body[0].end_lineno
    out_lines = out.splitlines(True)
    out_lines.insert(insert_after, HELPER)
    out = "".join(out_lines)
    ast.parse(out)
    Path(out_src).write_text(out, encoding="utf-8")
    Path(out_bin).write_bytes(b"".join(records))
    return len(records)


def _S_call(idx):
    return "_S(%d)" % idx


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("usage: build_strings.py app.py out_src.py out_strings.bin")
    n = build(sys.argv[1], sys.argv[2], sys.argv[3])
    print("build_strings: %d chaînes externalisées" % n)
