"""Geometry of the line chart, drawn by the server as a plain SVG."""

from datetime import date, timedelta
from math import ceil, floor, log10


def round_steps(low: float, high: float) -> list[float]:
    """Up to seven round values that cover the range, at least 1 € apart: labels have no cents."""
    spread = (high - low) or abs(high) * 0.1 or 1
    size = 10 ** floor(log10(spread / 4))
    step = next(size * factor for factor in (1, 2, 5, 10) if size * factor >= spread / 5)
    step = max(step, 1)
    first, last = floor(low / step), ceil(high / step)
    if first == last:
        last += 1
    return [index * step for index in range(first, last + 1)]


def line_chart(points: list[dict]) -> dict | None:
    """Positions in percent of the frame. A line needs two days."""
    if len(points) < 2:
        return None
    amounts = [point[name] for point in points for name in ("value", "put_in")]
    steps = round_steps(min(amounts), max(amounts))
    first, last = (date.fromisoformat(points[index]["day"]) for index in (0, -1))
    days = (last - first).days

    def across(day: date) -> float:
        return round((day - first).days / days * 100, 3)

    def down(amount: float) -> float:
        return round((steps[-1] - amount) / (steps[-1] - steps[0]) * 100, 3)

    places = [{**point, "x": across(date.fromisoformat(point["day"])),
               "y": down(point["value"])} for point in points]
    marks = {first + timedelta(days=round(days * part / 4)) for part in range(5)}
    form = "%b %Y" if days > 150 else "%d %b"
    return {
        "points": places,
        "value": " ".join(f"{place['x']},{place['y']}" for place in places),
        "put_in": " ".join(f"{place['x']},{down(place['put_in'])}" for place in places),
        "steps": [{"amount": step, "y": down(step)} for step in steps],
        "days": [{"label": day.strftime(form), "x": across(day)} for day in sorted(marks)],
    }


def squarify(items: list[dict], x: float, y: float, width: float, height: float) -> list[dict]:
    """Fill a rectangle with one tile per item, sized by "value", as square as possible."""
    items = sorted(items, key=lambda item: -item["value"])
    placed = []
    while items:
        unit = width * height / sum(item["value"] for item in items)
        side = min(width, height)

        def worst(row: list[dict], unit: float = unit, side: float = side) -> float:
            thick = sum(item["value"] for item in row) * unit / side
            lengths = [item["value"] * unit / thick for item in row]
            return max(max(length / thick, thick / length) for length in lengths)

        size = 1
        while size < len(items) and worst(items[:size + 1]) <= worst(items[:size]):
            size += 1
        row, items = items[:size], items[size:]
        thick = sum(item["value"] for item in row) * unit / side
        along = 0.0
        for item in row:
            length = item["value"] * unit / thick
            placed.append(item | (
                {"x": x, "y": y + along, "w": thick, "h": length} if width >= height
                else {"x": x + along, "y": y, "w": length, "h": thick}))
            along += length
        if width >= height:
            x, width = x + thick, width - thick
        else:
            y, height = y + thick, height - thick
    return placed


def tree_map(groups: list[dict], ratio: float = 2.4) -> list[dict]:
    """Groups, then accounts inside each group, in percent of the box that holds them."""
    def percent(tiles: list[dict], width: float, height: float) -> list[dict]:
        sides = {"x": width, "w": width, "y": height, "h": height}
        return [tile | {side: round(tile[side] / whole * 100, 3) for side, whole in sides.items()}
                for tile in tiles]

    return percent([
        group | {"tiles": percent(squarify(group["accounts"], 0, 0, group["w"], group["h"]),
                                  group["w"], group["h"])}
        for group in squarify(groups, 0, 0, 100 * ratio, 100)], 100 * ratio, 100)


FLOW_WIDTH, FLOW_HEIGHT, NODE = 1300, 560, 10


def flow(month: dict) -> dict | None:
    """The money of a month as bands: what comes in, the sections, then each line."""
    income = [line | {"kind": "income"} for line in month["income"]]
    if month["left"] < 0:
        income.append({"label": "Taken from savings", "value": -month["left"], "kind": "income"})
    sections = [{"label": "Invested", "kind": "invested", "lines": month["invested"]}]
    if month["left"] > 0:
        sections.append({"label": "Left over", "kind": "left", "lines": [],
                         "value": month["left"]})
    for rank, (label, lines) in enumerate(month["spending"].items(), 2):
        chosen = {line["color"] for line in lines}  # a section follows the color of all its lines
        sections.append({"label": label, "kind": f"c{rank}" if rank <= 6 else "c0", "lines": lines,
                         "add": True, "color": chosen.pop() if len(chosen) == 1 else ""})
    sections = [{"value": sum(line["value"] for line in section["lines"])} | section
                for section in sections if section["lines"] or "value" in section]
    total = sum(node["value"] for node in income)
    if not total:
        return None
    # "part" names what lights up together: a section, "s1", lights up its lines, "s1.0", "s1.1"...
    for rank, node in enumerate(income):
        node["part"] = f"i{rank}"
    for rank, section in enumerate(sections):
        section["part"] = f"s{rank}"
    lines = [line | {"kind": section["kind"], "parent": section,
                     "part": f"{section['part']}.{rank}"}
             for section in sections for rank, line in enumerate(section["lines"])]
    scale = max(FLOW_HEIGHT, 34 * len(lines), 60 * len(sections)) * 0.72 / total
    whole = {"label": "Comes in" if month["left"] >= 0 else "Goes out", "value": total,
             "kind": "income"}
    # Nodes, place, gap between them, and least room so that a small one can hold its label.
    columns = [(income, 210, 30, 24), ([whole], 450, 0, 60), (sections, 760, 24, 26),
               (lines, 1030, 8, 24)]
    rooms = [[max(node["value"] * scale, least) for node in nodes]
             for nodes, _, _, least in columns]
    # The label of the whole is above it, hence the margin.
    height = max(FLOW_HEIGHT, 60 + max(
        sum(room) + gap * (len(room) - 1)
        for room, (_, _, gap, _) in zip(rooms, columns, strict=True)))
    for (nodes, x, gap, _), room in zip(columns, rooms, strict=True):
        y = (height - sum(room) - gap * (len(nodes) - 1)) / 2
        for node, space in zip(nodes, room, strict=True):
            size = max(node["value"] * scale, 2)
            top = y + (space - size) / 2
            node |= {"x": x, "y": top, "h": size, "middle": top + size / 2, "out": top, "in": top}
            y += space + gap
    bands = []

    def link(start: dict, end: dict, node: dict) -> None:
        """A band as thick as the node that it feeds, or that feeds it."""
        value = node["value"]
        thick, left, right = value * scale, start["x"] + NODE, end["x"]
        middle, top, bottom = (left + right) / 2, start["out"], end["in"]
        bands.append({"kind": node["kind"], "node": node, "value": value,
                      "label": f"{start['label']} → {end['label']}",
                      "path": f"M{left},{top:.1f}C{middle},{top:.1f} {middle},{bottom:.1f} "
                              f"{right},{bottom:.1f}V{bottom + thick:.1f}C{middle},"
                              f"{bottom + thick:.1f} {middle},{top + thick:.1f} "
                              f"{left},{top + thick:.1f}Z"})
        start["out"] += thick
        end["in"] += thick

    for node in income:
        link(node, whole, node)
    for section in sections:
        link(whole, section, section)
    for line in lines:
        link(line["parent"], line, line)
    return {"height": round(height), "income": income, "whole": whole, "sections": sections,
            "lines": lines, "bands": bands}
