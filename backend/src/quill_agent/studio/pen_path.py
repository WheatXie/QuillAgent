"""手绘短记法。只解释五种绝对坐标命令，输出工作台原有的三次曲线。"""

import re
from collections.abc import Iterator

_TOKEN = re.compile(r"[MLQCZ]|-?(?:[0-9]{1,4}(?:\.[0-9]+)?|\.[0-9]+)(?![.0-9])")
_ARITY = {"M": 2, "L": 2, "Q": 4, "C": 6, "Z": 0}
_MAX_D = 4096
_MAX_PENS = 40
_EDGE = 100
_MAX_LOCAL = 1024
_MAX_VALUES = 98


def _tokens(text: str) -> Iterator[str]:
    if not text or len(text) > _MAX_D:
        raise ValueError("每组 d 需要 1 到 4096 个字符")
    end = 0
    for match in _TOKEN.finditer(text):
        if text[end : match.start()].strip(" ,\n\r\t"):
            raise ValueError("d 仅接受大写 M、L、Q、C、Z 和 0 到 100 的坐标")
        yield match[0]
        end = match.end()
    if text[end:].strip(" \n\r\t"):
        raise ValueError("d 末尾有无效内容")


def _segments(text: str) -> Iterator[tuple[str, list[float]]]:
    stream = _tokens(text)
    last = ""
    for token in stream:
        if token in _ARITY:
            command = token
            values: list[float] = []
        elif last:
            command = last
            values = [float(token)]
        else:
            raise ValueError("请用 M 开始新笔画")
        while len(values) < _ARITY[command]:
            coord = next(stream, "")
            if not coord or coord in _ARITY:
                raise ValueError(f"{command} 后需要 {_ARITY[command]} 个坐标值")
            values.append(float(coord))
        if any(abs(v) > _MAX_LOCAL for v in values):
            raise ValueError("局部坐标需要在 0 到 100 之间")
        yield command, values
        last = {"M": "L", "Z": ""}.get(command, command)


def _cubic(a: float, b: float, values: list[float]) -> list[float]:
    """把直线或二次曲线等价升阶，弧度、起止点和用户用笔方向不变。"""
    if len(values) == _ARITY["C"]:
        return values
    x, y = values[-2:]
    u, v = values[:2] if len(values) == _ARITY["Q"] else ((a + x) / 2, (b + y) / 2)
    return [(a + 2 * u) / 3, (b + 2 * v) / 3, (x + 2 * u) / 3, (y + 2 * v) / 3, x, y]


def paths(text: str) -> Iterator[list[float]]:
    """每次提笔独立存一条 Ink。闭合不连接下一个子路径。"""
    path: list[float] = []
    closed = False
    for command, values in _segments(text):
        if command == "M":
            if path:
                yield path
            path, closed = values, False
            continue
        if not path or closed:
            raise ValueError("请用 M 另起一笔")
        segment = values
        if command == "Z":
            closed = True
            segment = path[:2]
            if segment == path[-2:]:
                continue
        path.extend(_cubic(path[-2], path[-1], segment))
        if len(path) > _MAX_VALUES:
            raise ValueError("单笔最多 16 段，请提笔后继续")
    if not path:
        raise ValueError("d 至少需要一笔")
    yield path


def _fit_grid(paths: list[list[float]]) -> None:
    """一个控制点越过画板，不必重算整张图。同一图的每一笔等比平移缩放，绝不截弯。"""
    coords = [value for path in paths for value in path]
    if not coords:
        return
    minimum, maximum = min(coords), max(coords)
    if minimum >= 0 and maximum <= _EDGE:
        return
    if maximum <= minimum:
        raise ValueError("线稿没有有效范围")
    for line in paths:
        line[:] = [(v - minimum) * _EDGE / (maximum - minimum) for v in line]


def expand(items: object) -> object:
    """展开同色连写后仍使用原有坐标、长度、线宽、色值与总量校验。"""
    if not isinstance(items, list):
        return items
    output: list[object] = []
    compact: list[list[float]] = []
    for item in items:
        if not isinstance(item, dict) or "d" not in item:
            output.append(item)
        else:
            props = dict(item)
            text = props.pop("d")
            if not isinstance(text, str) or "path" in props:
                raise ValueError("每笔只给 d 字符串或 path 数组其中之一")
            for path in paths(text):
                compact.append(path)
                output.append({**props, "path": path})
        if len(output) > _MAX_PENS:
            raise ValueError("一幅插画最多 40 笔")
    if len(compact) == len(output):
        _fit_grid(compact)
    return output
