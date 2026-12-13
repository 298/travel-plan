#!/usr/bin/env python3
"""Check one itinerary path, offline. No external packages or file writes."""
import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sys


def require(ok, message):
    if not ok:
        raise ValueError(message)


def label(value):
    require(isinstance(value, str) and value.strip(), "缺少有效文字")
    return value.strip()


def fields(record, names):
    require(isinstance(record, dict), "需提供对象")
    for key in names.split():
        require(key in record, f"缺少 {key}")
        label(record[key])


def instant(clock, day):
    text = label(clock)
    if re.fullmatch(r'\d\d:\d\d', text):
        text = day['date'] + 'T' + text + day['tz']
    require(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d[+-]\d\d:[0-5]\d', text),
            f"时刻 {text} 需要 HH:MM 或带偏移的完整日期时间")
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def minutes(delta):
    return delta // timedelta(minutes=1)


def amount(text):
    text = label(text)
    require(re.fullmatch(r'\d{1,15}(\.\d{1,6})?', text), "金额需为非负十进制字符串，未知金额请填 ?")
    return Decimal(text)


def check(data, root):
    require(isinstance(data, dict), "需要一份行程对象")
    errors, notes, daily = [], [], []
    bills = {}
    bags = {}
    days = data.get("days")
    require(isinstance(days, list) and days, "days 不能为空")
    previous = last_date = last_place = None
    for num, day in enumerate(days, 1):
        context = f"第 {num} 天"
        try:
            fields(day, "date tz")
            require(re.fullmatch(r'\d{4}-\d\d-\d\d', day['date']), "日期需为 YYYY-MM-DD")
            current = date.fromisoformat(day['date'])
            if last_date and current != last_date + timedelta(days=1):
                notes.append(f"{context} 日期不连续，核对跨夜、换日线或漏天")
            last_date = current
            require(re.fullmatch(r"[+-]\d\d:[0-5]\d", day["tz"]), "无效时刻偏移")
            instant("00:00", day)
            window = day['window']
            require(isinstance(window, list) and len(window) == 2, "window 应有两个时刻")
            first, last = [instant(t, day) for t in window]
            if "T" in window[0]:
                require(window[0][:10] == day["date"], "核查起点日期与当日不符")
            require(first < last, "当日核查范围无效")
            rows = day["rows"]
            require(isinstance(rows, list) and rows, "rows 不能为空")
            if previous and first < previous:
                errors.append(f"{context} 与前一天重叠 {minutes(previous-first)} 分钟")
            elif previous and first > previous:
                notes.append(f"{context} 跨日间隔 {minutes(first-previous)} 分钟，核对住宿或夜间移动")
            previous = first
            stops, spans = [], []
            for i, row in enumerate(rows, 1):
                context = f"第 {num} 天第 {i} 行"
                require(isinstance(row, list) and len(row) in (5, 6), "每行需 5 项和可选的补充对象")
                start, end = [instant(t, day) for t in row[:2]]
                src, dst, _ = map(label, row[2:5])
                extra = row[5] if len(row) == 6 else {}
                require(isinstance(extra, dict), "补充信息需为对象")
                if start != previous:
                    issue = "空档" if start > previous else "重叠"
                    errors.append(f"{context} 前有{issue} {abs(minutes(start-previous))} 分钟")
                length = minutes(end-start)
                if length <= 0:
                    errors.append(f"{context} 时长须大于零，跨日请带日期")
                if 'minutes' in extra:
                    require(type(extra['minutes']) is int, "minutes 应为整数")
                    if extra['minutes'] != length:
                        errors.append(f"{context} 标注用时不符，实际 {length} 分钟")
                if last_place and src != last_place:
                    errors.append(f"{context} 缺少从 {last_place} 到 {src} 的衔接")
                if not stops or stops[-1][1] != src:
                    stops.append([len(stops)+1, src])
                origin = len(stops)
                if dst != src:
                    stops.append([len(stops)+1, dst])
                spans.append([origin, len(stops), length])
                previous, last_place = end, dst
                if "bag" in extra:
                    event = label(extra["bag"])
                    op, bag = event[0], label(event[1:])
                    require(op in "+-", "bag 使用 +寄存编号 或 -寄存编号")
                    if op == "+":
                        if bag in bags:
                            errors.append(f"{context} {bag} 重复寄存")
                        bags[bag] = dst
                    elif bags.pop(bag, None) != dst:
                        errors.append(f"{context} {bag} 缺寄存记录或取件地点不符")
                if 'critical' in extra:
                    fields(extra['critical'], 'when switch fallback')
                if 'by' in extra or 'buffer' in extra:
                    margin = extra['buffer']
                    require(type(margin) is int and margin >= 0, "buffer 应为非负分钟数")
                    slack = minutes(instant(extra['by'], day)-end) - margin
                    if slack < 0:
                        errors.append(f"{context} 距截止所需余量还差 {-slack} 分钟")
            context = f"第 {num} 天"
            if last != previous:
                errors.append(f"{context} 最后一行与日程终点相差 {abs(minutes(last-previous))} 分钟")
            if "map" in day:
                pairs = day["map"]
                if not isinstance(pairs, list) or pairs != stops or any(type(p[0]) is not int for p in pairs):
                    errors.append(f"{context} 地图编号或地名与路线不符")
            else:
                notes.append(f"{context} 未比对地图清单")
            daily.append({"date": day["date"], "stops": stops, "legs": spans})
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            errors.append(f"{context} 数据错误 {exc}")
            previous = last_place = None
    for bag, place in bags.items():
        errors.append(f"{bag} 留在 {place} 未取")
    for key in ("costs", "tasks", "files"):
        items = data.get(key, [])
        require(isinstance(items, list), f"{key} 需要列表")
        if not items:
            notes.append(f"未检查 {key}")
        for i, item in enumerate(items, 1):
            try:
                if key == "costs":
                    fields(item, "item currency paid due")
                    curr = item['currency']
                    bill = bills.setdefault(curr, {"paid": Decimal(0), "due": Decimal(0)})
                    for kind in ("paid", "due"):
                        if item[kind] == "?":
                            notes.append(f"{curr} {item['item']} {kind} 金额未定，仅汇总已知部分")
                            continue
                        bill[kind] += amount(item[kind])
                elif key == "tasks":
                    fields(item, "item status deadline refund")
                else:
                    file = (root / label(item)).resolve()
                    require(root in file.parents and file.is_file() and file.stat().st_size,
                            "本地资源不在目录内、缺失或为空")
            except (OSError, ValueError, RuntimeError, InvalidOperation) as exc:
                errors.append(f"{key} 第 {i} 项 {exc}")
    if data.get('costs') and not (isinstance(data.get('excluded'), str) and data['excluded'].strip()):
        errors.append("缺少重要不含项 excluded")
    return dict(errors=errors, notes=notes, days=daily, known=bills)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--json", action="store_true", help="输出每日编号、分段分钟和已知金额")
    args = parser.parse_args()
    try:
        report = check(json.loads(args.file.read_text(encoding="utf-8-sig")), args.file.resolve().parent)
    except (ValueError, OSError, RuntimeError, RecursionError) as exc:
        print(f"无法读取行程 {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, default=str))
    else:
        for message in report['errors']:
            print("需修正", message)
        for message in report['notes']:
            print("需核对", message)
        print(f"已读 {len(report['days'])} 天，{len(report['errors'])} 个结构问题。未核验事实和成品。")
    return int(bool(report["errors"]))


if __name__ == "__main__":
    sys.exit(main())
