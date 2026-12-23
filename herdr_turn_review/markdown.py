"""AI 回答的轻量 Markdown 渲染：输出去掉标记的带样式文本行，仅使用标准库。

覆盖回答中常见的写法：标题、列表、引用、代码块、行内代码、强调、删除线、链接、分隔线和表格。
不解析 HTML；无法识别的写法按原文保留。每行由若干 (文本, 样式) 片段组成，由界面按列宽折行和着色。
"""
import re


NORMAL = 'normal'
BOLD = 'bold'
ITALIC = 'italic'
BOLD_ITALIC = 'bold_italic'
STRIKE = 'strike'
CODE = 'code'
CODE_BLOCK = 'code_block'
HEADING = 'heading'
QUOTE = 'quote'
BULLET = 'bullet'
RULE = 'rule'
TABLE = 'table'

_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
_ATX = re.compile(r'^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$')
_SETEXT = re.compile(r'^ {0,3}(=+|-+)[ \t]*$')
_RULE = re.compile(r'^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$')
_QUOTE = re.compile(r'^ {0,3}>\s?(.*)$')
_BULLET = re.compile(r'^(\s*)[-*+]\s+(.*)$')
_ORDERED = re.compile(r'^(\s*)(\d+)[.)]\s+(.*)$')
_TABLE_SEP = re.compile(r'^\s*\|?\s*:?-{1,}:?\s*(?:\|\s*:?-{1,}:?\s*)+\|?\s*$')
_LINK = re.compile(r'\[([^\[\]\n]*)\]\(\s*<?([^()\s<>]+)>?(?:\s+["\'][^"\']*["\'])?\s*\)')
_AUTOLINK = re.compile(r'<([A-Za-z][A-Za-z0-9+.-]*://[^\s<>]+|[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+)>')
_ESCAPABLE = set('\\`*_{}[]()#+-.!|>~')
_EMPHASIS = (
    ('***', BOLD_ITALIC, None),
    ('**', BOLD, None),
    ('__', BOLD, 'word'),
    ('~~', STRIKE, None),
    ('*', ITALIC, None),
    ('_', ITALIC, 'word'),
)


def _add(runs, text, style):
    if not text:
        return
    if runs and runs[-1][1] == style:
        runs[-1] = (runs[-1][0] + text, style)
    else:
        runs.append((text, style))


def _nested_base(base, outer):
    if base == HEADING:
        return HEADING
    if base in (NORMAL, QUOTE):
        return outer
    if base == BOLD_ITALIC or base == outer:
        return base
    if {base, outer} == {BOLD, ITALIC}:
        return BOLD_ITALIC
    return outer


def _closing_ticks(text, start, ticks):
    position = start
    while True:
        position = text.find(ticks, position)
        if position < 0:
            return None
        end = position + len(ticks)
        if (position == 0 or text[position - 1] != '`') and (end >= len(text) or text[end] != '`'):
            return position
        position = end


def _closing_marker(text, start, marker, boundary):
    position = start
    while True:
        position = text.find(marker, position)
        if position < 0:
            return None
        if marker == '*':
            if text.startswith('**', position):
                while position < len(text) and text[position] == '*':
                    position += 1
                continue
        elif marker == '_' and text.startswith('__', position):
            position += 2
            continue
        end = position + len(marker)
        if boundary == 'word' and end < len(text) and (text[end].isalnum() or text[end] == '_'):
            position = end
            continue
        return position


def inline(text, base=NORMAL):
    """解析一行中的行内 Markdown，返回 (文本, 样式) 片段。"""
    runs = []
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        if char == '\\' and index + 1 < size and text[index + 1] in _ESCAPABLE:
            _add(runs, text[index + 1], base)
            index += 2
            continue
        if char == '`':
            end = index
            while end < size and text[end] == '`':
                end += 1
            ticks = text[index:end]
            close = _closing_ticks(text, end, ticks)
            if close is None:
                _add(runs, ticks, base)
                index = end
                continue
            code = text[end:close]
            if len(code) >= 2 and code.startswith(' ') and code.endswith(' ') and code.strip(' '):
                code = code[1:-1]
            _add(runs, code, CODE)
            index = close + len(ticks)
            continue
        if char == '!' and text.startswith('![', index):
            match = _LINK.match(text, index + 1)
            if match:
                _add(runs, match.group(1) or match.group(2), base)
                index = match.end()
                continue
        if char == '[':
            match = _LINK.match(text, index)
            if match:
                label, url = match.group(1), match.group(2)
                if label and label != url:
                    for piece, style in inline(label, base):
                        _add(runs, piece, style)
                else:
                    _add(runs, url, base)
                index = match.end()
                continue
        if char == '<':
            match = _AUTOLINK.match(text, index)
            if match:
                _add(runs, match.group(1), base)
                index = match.end()
                continue
        matched = False
        for marker, style, boundary in _EMPHASIS:
            if not text.startswith(marker, index):
                continue
            if marker == '*' and text.startswith('**', index) and not text.startswith('***', index):
                continue
            if boundary == 'word' and index > 0 and (text[index - 1].isalnum() or text[index - 1] == '_'):
                continue
            close = _closing_marker(text, index + len(marker), marker, boundary)
            if close is None:
                continue
            inner = text[index + len(marker):close]
            if not inner or inner[0].isspace() or inner[-1].isspace():
                continue
            for piece, piece_style in inline(inner, _nested_base(base, style)):
                _add(runs, piece, piece_style)
            index = close + len(marker)
            matched = True
            break
        if matched:
            continue
        _add(runs, char, base)
        index += 1
    return runs


def _starts_block(line):
    return bool(_FENCE.match(line) or _ATX.match(line) or _RULE.match(line) or _QUOTE.match(line)
                or _BULLET.match(line) or _ORDERED.match(line))


def _table_row(line, base):
    stripped = line.strip()
    if stripped.startswith('|'):
        stripped = stripped[1:]
    if stripped.endswith('|'):
        stripped = stripped[:-1]
    runs = []
    for index, cell in enumerate(stripped.split('|')):
        if index:
            _add(runs, ' │ ', TABLE)
        for piece, style in inline(cell.strip(), base):
            _add(runs, piece, style)
    return runs


def render(text, width=40):
    """把 Markdown 文本渲染为若干行，每行是 (文本, 样式) 片段列表。"""
    lines = str(text).splitlines()
    rows = []
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        if not line.strip():
            rows.append([])
            index += 1
            continue
        fence = _FENCE.match(line)
        if fence and not (fence.group(1)[0] == '`' and '`' in fence.group(2)):
            marker = fence.group(1)
            char = marker[0]
            index += 1
            while index < total:
                stripped = lines[index].strip()
                if len(stripped) >= len(marker) and set(stripped) == {char}:
                    index += 1
                    break
                rows.append([(lines[index], CODE_BLOCK)] if lines[index] else [])
                index += 1
            continue
        if '|' in line and index + 1 < total and _TABLE_SEP.match(lines[index + 1]):
            rows.append(_table_row(line, BOLD))
            index += 2
            while index < total and lines[index].strip() and '|' in lines[index]:
                rows.append(_table_row(lines[index], NORMAL))
                index += 1
            continue
        heading = _ATX.match(line)
        if heading:
            content = re.sub(r'[ \t]+#+[ \t]*$', '', heading.group(2) or '')
            rows.append(inline(content.strip(), HEADING))
            index += 1
            continue
        if index + 1 < total and _SETEXT.match(lines[index + 1]) and not _starts_block(line):
            rows.append(inline(line.strip(), HEADING))
            index += 2
            continue
        if _RULE.match(line):
            rows.append([('─' * max(1, width), RULE)])
            index += 1
            continue
        quote = _QUOTE.match(line)
        if quote:
            rows.append([('│ ', QUOTE)] + inline(quote.group(1), QUOTE))
            index += 1
            continue
        bullet = _BULLET.match(line)
        if bullet:
            rows.append([(bullet.group(1) + '• ', BULLET)] + inline(bullet.group(2), NORMAL))
            index += 1
            continue
        ordered = _ORDERED.match(line)
        if ordered:
            rows.append([(ordered.group(1) + ordered.group(2) + '. ', BULLET)] + inline(ordered.group(3), NORMAL))
            index += 1
            continue
        rows.append(inline(line, NORMAL))
        index += 1
    return rows
