"""Compare only the user-selected, located excerpts in a UTF-8 JSON packet."""

import argparse
from difflib import SequenceMatcher
import json
from pathlib import Path
import sys
import unicodedata


class PacketError(ValueError):
    """The scoped packet cannot be interpreted safely."""


def required_text(record, key):
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PacketError(f"{key} 须为非空字符串")
    return value


def sequence(record, key):
    values = record.get(key)
    if not isinstance(values, list):
        raise PacketError(f"{key} 须为数组")
    return values


def identity(value):
    if value is None:
        return None
    token = unicodedata.normalize("NFKC", value).strip().casefold()
    unknown = {"?", "-", "未知", "未确认", "待确认", "待核", "不详", "未提供",
               "不明", "待核实", "unknown", "unconfirmed", "n/a", "null"}
    return None if token in unknown else token


def unique_key(value):
    # Catch duplicated object keys before a JSON parser silently overwrites them.
    result = {}
    for key, item in value:
        if key in result:
            raise PacketError(f"JSON 字段重复：{key}")
        result[key] = item
    return result


def prepare_documents(records, is_baseline):
    documents = {}
    for entry in records:
        if not isinstance(entry, dict):
            raise PacketError("文件条目须为对象")
        doc = dict(entry)
        for key in ("id", "version"):
            required_text(doc, key)
        if doc["id"] in documents:
            raise PacketError(f'文件编号重复：{doc["id"]}')
        if is_baseline:
            recipients = sequence(doc, "common_to")
            if not all(isinstance(x, str) and x.strip() for x in recipients):
                raise PacketError("common_to 仅接受文件编号")
        else:
            required_text(doc, "stage")
            for key in ("subject", "project", "lot"):
                if key not in doc or (doc[key] is not None and
                                      (not isinstance(doc[key], str) or not doc[key].strip())):
                    raise PacketError(f"{key} 已知时填标识，未知时填 null")
        units = []
        locations = set()
        for item in sequence(doc, "units"):
            if not isinstance(item, dict):
                raise PacketError("摘录须为对象")
            loc = required_text(item, "loc")
            if loc in locations:
                raise PacketError(f'同版文件内位置重复：{doc["id"]} / {loc}')
            locations.add(loc)
            if "text" not in item:
                raise PacketError("可读片段填 text，不可读片段填 text=null 和 reason")
            raw = item["text"]
            if raw is None:
                units.append({"loc": loc, "text": None,
                              "reason": required_text(item, "reason")})
                continue
            required_text(item, "text")
            if len(raw) > 4000:
                raise PacketError(f"单个摘录超过 4000 字符，请按可回找位置拆分：{loc}")
            offsets = [i for i, char in enumerate(raw) if not char.isspace()]
            units.append({"loc": loc, "text": raw, "offsets": offsets,
                          "norm": "".join(raw[i] for i in offsets)})
        if not units:
            raise PacketError("每份文件至少登记一个摘录或一项不可读缺口")
        doc["units"] = units
        documents[doc["id"]] = doc
    return documents


def passage(doc, unit, offset, size):
    start = unit["offsets"][offset]
    end = unit["offsets"][offset + size - 1] + 1
    return {"document": doc["id"], "version": doc["version"], "loc": unit["loc"],
            "start_char": start + 1, "end_char": end, "quote": unit["text"][start:end]}


def origin_matches(fragment, sources, minimum):
    matches = []
    partial = []
    for doc in sources:
        for unit in doc["units"]:
            if unit["text"] is None:
                continue
            pos = unit["norm"].find(fragment)
            if pos >= 0:
                matches.append(passage(doc, unit, pos, len(fragment)))
            else:
                blocks = SequenceMatcher(None, fragment, unit["norm"], autojunk=False).get_matching_blocks()
                for start, basis_start, length in blocks:
                    if length >= minimum:
                        partial.append((start, length, passage(doc, unit, basis_start, length)))
    return matches, partial


def review_pair(left, right, available, minimum):
    sources = [doc for doc in available if left["id"] in doc["common_to"]
               and right["id"] in doc["common_to"]]
    gaps = [{"document": doc["id"], "version": doc["version"], "loc": unit["loc"],
             "reason": unit["reason"]} for doc in [left, right, *sources]
            for unit in doc["units"] if unit["text"] is None]
    result = {
        "pair": [left["id"], right["id"]],
        "versions": [left["version"], right["version"]],
        "stages": [left["stage"], right["stage"]],
        "basis_used": [{"id": d["id"], "version": d["version"]} for d in sources],
        "gaps": gaps, "readable_unit_pairs_compared": 0, "candidates": [],
    }
    if any(identity(d[k]) is None for d in (left, right) for k in ("project", "lot", "subject")):
        result["status"] = "blocked_unknown_project_lot_or_subject"
        return result
    if any(identity(left[k]) != identity(right[k]) for k in ("project", "lot")):
        result["status"] = "blocked_different_project_or_lot"
        return result
    if identity(left["subject"]) == identity(right["subject"]):
        result["status"] = "blocked_same_subject"
        return result
    for a in left["units"]:
        if a["text"] is None:
            continue
        for b in right["units"]:
            if b["text"] is None:
                continue
            result["readable_unit_pairs_compared"] += 1
            blocks = SequenceMatcher(None, a["norm"], b["norm"], autojunk=False).get_matching_blocks()
            for ai, bi, size in blocks:
                if size < minimum:
                    continue
                hits, partial = origin_matches(a["norm"][ai:ai + size], sources, minimum)
                if hits:
                    basis = "found_in_declared_common_source"
                elif partial:
                    basis = "partial_common_source_overlap"
                elif any(u["text"] is not None for d in sources for u in d["units"]):
                    basis = "whole_span_unlocated_in_read_common_source_units"
                elif sources:
                    basis = "common_source_unreadable"
                else:
                    basis = "no_declared_common_source_for_pair"
                result["candidates"].append({
                    "left": passage(left, a, ai, size), "right": passage(right, b, bi, size),
                    "normalized_characters": size, "basis_status": basis, "basis_locations": hits,
                    "partial_basis_locations": [
                        {"left": passage(left, a, ai + start, length),
                         "right": passage(right, b, bi + start, length), "basis": cite}
                        for start, length, cite in partial
                    ],
                })
    count = result["readable_unit_pairs_compared"]
    result["status"] = "compared_selected_readable_excerpts" if count else "no_readable_unit_pair"
    return result


def compare(packet):
    if not isinstance(packet, dict):
        raise PacketError("材料包须为 JSON 对象")
    scope = required_text(packet, "scope")
    minimum = packet.get("min_chars", 12)
    if type(minimum) is not int or not 1 <= minimum <= 4000:
        raise PacketError("min_chars 须为 1—4000 的整数")
    documents = prepare_documents(sequence(packet, "documents"), False)
    baselines = prepare_documents(sequence(packet, "baselines") if "baselines" in packet else [], True)
    if set(documents) & set(baselines):
        raise PacketError("投标材料与底本编号必须唯一")
    for doc in baselines.values():
        if set(doc["common_to"]) - documents.keys():
            raise PacketError("底本 common_to 含未登记文件")
    results = []
    seen = set()
    for pair in sequence(packet, "pairs"):
        if (not isinstance(pair, list) or len(pair) != 2 or
                not all(isinstance(k, str) and k in documents for k in pair)):
            raise PacketError("每个 pair 都须为两个已登记的投标材料编号")
        key = frozenset(pair)
        if len(key) != 2 or key in seen:
            raise PacketError("重复比较或与自身比较")
        seen.add(key)
        results.append(review_pair(documents[pair[0]], documents[pair[1]],
                                   baselines.values(), minimum))
    if not results:
        raise PacketError("请明确列出要比较的文件对")
    return {
        "scope": scope, "min_chars": minimum,
        "method": "仅比指定文段与对象对。只移除空白，保留大小写、标点和数字。"
                  "按顺序取一组不重叠的连续相同片段；位置为原摘录中从 1 起、含两端的字符号。"
                  "每处底本摘录仅列首次整段命中，同时单列达到本次长度门槛的局部底本对应。"
                  "未定位整段或仅剩标点差异均不能据以认定系独立新增。"
                  "片段数和长度仅用于回找，未命中不表示排除，结果不判断来源归责或法律后果。",
        "pairs": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path, help="UTF-8 JSON 输入文件")
    parser.add_argument("-o", "--output", type=Path, help="新建 UTF-8 JSON 结果，省略时输出到终端")
    args = parser.parse_args()
    try:
        packet = json.loads(args.packet.read_text(encoding="utf-8-sig"),
                            object_pairs_hook=unique_key)
        payload = json.dumps(compare(packet), ensure_ascii=False, indent=2) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as handle:
                handle.write(payload)
        else:
            sys.stdout.buffer.write(payload.encode("utf-8"))
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()

