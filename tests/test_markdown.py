import curses
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.helpers import settle
from tests.test_tui import Screen

from herdr_turn_review.markdown import (BOLD, BOLD_ITALIC, BULLET, CODE, CODE_BLOCK, HEADING, ITALIC, NORMAL, QUOTE,
                                        RULE, STRIKE, TABLE, inline, render)
from herdr_turn_review.tui import (ReviewUI, conversation_lines, conversation_runs, run_attr, scroll_runs,
                                   wrap_runs)


EXAMPLE = Path(__file__).parents[1] / 'examples/conversation-rollout.jsonl'


def text_of(rows):
    return [''.join(text for text, _ in row) for row in rows]


def screen_rows(screen):
    """按终端的行、列顺序拼接每次写入的文本。"""
    rows = {}
    for y, x, text in screen.cells:
        rows.setdefault(y, []).append((x, len(text), text))
    return {y: ''.join(text for _, _, text in sorted(parts)) for y, parts in rows.items()}


class InlineTest(unittest.TestCase):
    def test_emphasis_code_and_escapes(self):
        runs = inline('a **bold** *it* _u_ __d__ ***both*** ~~gone~~ `x *y*` \\*lit\\*')
        self.assertEqual(runs, [('a ', NORMAL), ('bold', BOLD), (' ', NORMAL), ('it', ITALIC), (' ', NORMAL),
                                ('u', ITALIC), (' ', NORMAL), ('d', BOLD), (' ', NORMAL), ('both', BOLD_ITALIC),
                                (' ', NORMAL), ('gone', STRIKE), (' ', NORMAL), ('x *y*', CODE), (' *lit*', NORMAL)])

    def test_underscores_in_identifiers_and_spaced_asterisks_stay_literal(self):
        for text in ('my_var_name', '2 * 3 * 4', 'a_b_c_d', 'unclosed **bold', '`unclosed'):
            self.assertEqual(inline(text), [(text, NORMAL)])

    def test_links_images_and_autolinks_show_readable_text(self):
        self.assertEqual(inline('[docs](https://example.com/a) tail'), [('docs tail', NORMAL)])
        self.assertEqual(inline('[https://x.example](https://x.example)'), [('https://x.example', NORMAL)])
        self.assertEqual(inline('![diagram](img.png)'), [('diagram', NORMAL)])
        self.assertEqual(inline('see <https://auto.example/x>'), [('see https://auto.example/x', NORMAL)])
        self.assertEqual(inline('<div> [a](u "title")'), [('<div> a', NORMAL)])

    def test_inline_code_inside_emphasis_keeps_code_style(self):
        self.assertEqual(inline('**call `now()`**'), [('call ', BOLD), ('now()', CODE)])


class BlockTest(unittest.TestCase):
    def test_headings_lists_quotes_rule_and_code_fence(self):
        source = '\n'.join(['# One ##', '## Two', '- **item**', '  * nested', '1. first', '2) second', '> quoted',
                            '---', '```python', '# not heading', '- not list', '', 'x = 1', '```', 'Setext', '==='])
        rows = render(source, width=12)
        self.assertEqual(text_of(rows), ['One', 'Two', '• item', '  • nested', '1. first', '2. second', '│ quoted',
                                         '────────────', '# not heading', '- not list', '', 'x = 1', 'Setext'])
        self.assertEqual(rows[0], [('One', HEADING)])
        self.assertEqual(rows[2], [('• ', BULLET), ('item', BOLD)])
        self.assertEqual(rows[3], [('  • ', BULLET), ('nested', NORMAL)])
        self.assertEqual(rows[4], [('1. ', BULLET), ('first', NORMAL)])
        self.assertEqual(rows[6], [('│ ', QUOTE), ('quoted', QUOTE)])
        self.assertEqual(rows[7], [('─' * 12, RULE)])
        self.assertEqual(rows[8], [('# not heading', CODE_BLOCK)])
        self.assertEqual(rows[11], [('x = 1', CODE_BLOCK)])
        self.assertEqual(rows[12], [('Setext', HEADING)])

    def test_unclosed_fence_and_tilde_fence_render_as_code(self):
        rows = render('~~~\n**raw**\n', width=10)
        self.assertEqual(rows, [[('**raw**', CODE_BLOCK)]])

    def test_table_hides_separator_and_styles_header(self):
        rows = render('| Name | Value |\n| --- | :---: |\n| a | **1** |\n', width=20)
        self.assertEqual(rows, [[('Name', BOLD), (' │ ', TABLE), ('Value', BOLD)],
                                [('a', NORMAL), (' │ ', TABLE), ('1', BOLD)]])

    def test_plain_lines_and_blank_lines_are_preserved(self):
        rows = render('line one\n\nline two\n', width=20)
        self.assertEqual(text_of(rows), ['line one', '', 'line two'])


class LayoutTest(unittest.TestCase):
    def test_wrap_runs_keeps_style_and_marks_continuation(self):
        rows = wrap_runs([('ab', NORMAL), ('cdefgh', BOLD)], 4)
        self.assertEqual(rows, [[('ab', NORMAL), ('cd', BOLD)], [('↪ ef', BOLD)], [('↪ gh', BOLD)]])

    def test_wrap_runs_respects_wide_characters_and_combining_marks(self):
        rows = wrap_runs([('中文e\u0301x', NORMAL)], 4)
        self.assertEqual(text_of(rows), ['中文', '↪ e\u0301x'])

    def test_scroll_runs_drops_display_columns_without_splitting_wide_characters(self):
        runs = [('中a', NORMAL), ('bc', BOLD)]
        self.assertEqual(scroll_runs(runs, 2), [('a', NORMAL), ('bc', BOLD)])
        self.assertEqual(scroll_runs(runs, 1), [('a', NORMAL), ('bc', BOLD)])
        self.assertEqual(scroll_runs(runs, 0), runs)
        self.assertEqual(scroll_runs(runs, 6), [])

    def test_run_attributes_map_markdown_styles(self):
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            self.assertEqual(run_attr('heading', False), curses.A_BOLD)
            self.assertEqual(run_attr('code', False), 0)
            self.assertEqual(run_attr('quote', False), curses.A_DIM)
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=True), \
                patch('herdr_turn_review.tui.curses.color_pair', side_effect=lambda number: number * 256):
            self.assertEqual(run_attr('heading'), curses.A_BOLD | 3 * 256)
            self.assertEqual(run_attr('code'), 4 * 256)


class ConversationMarkdownTest(unittest.TestCase):
    def setUp(self):
        self.ui = ReviewUI(EXAMPLE)
        self.addCleanup(self.ui.close)
        settle(self.ui, 1)

    def draw(self, size=(30, 110)):
        screen = Screen(size)
        with patch('herdr_turn_review.tui.curses.has_colors', return_value=False):
            self.ui.draw(screen)
        return screen

    def test_ai_response_is_rendered_as_markdown_while_question_stays_verbatim(self):
        self.ui.turn()['inputs'] = ['请看 **这个问题** 的 `原文`']
        self.ui.turn()['answers'] = ['## 结论\n\n- 使用 **加粗** 与 `行内代码`\n- 详见 [文档](https://example.com)\n\n'
                                     '```python\nprint("hi")\n```\n\n> 注意']
        screen = self.draw()
        rows = '\n'.join(screen_rows(screen).values())
        self.assertIn('请看 **这个问题** 的 `原文`', rows)
        self.assertIn('结论', rows)
        self.assertIn('• 使用 加粗 与 行内代码', rows)
        self.assertIn('• 详见 文档', rows)
        self.assertIn('print("hi")', rows)
        self.assertIn('│ 注意', rows)
        for marker in ('## 结论', '**加粗**', '`行内代码`', '[文档]', '```python', '```'):
            self.assertNotIn(marker, rows)
        attrs = {(text, attr) for _, _, text, attr in screen.attributes}
        self.assertIn(('结论', curses.A_BOLD), attrs)
        self.assertIn(('加粗', curses.A_BOLD), attrs)
        self.assertIn(('print("hi")', 0), attrs)

    def test_markdown_answer_still_wraps_scrolls_and_pans(self):
        self.ui.turn()['answers'] = ['**开头标记**\n\n' + 'START_OF_LINE ' + '很长的回答' * 12 + ' END_OF_LINE']
        self.draw((24, 100))
        self.ui.scroll = 10000
        screen = self.draw((24, 100))
        self.assertIn('END_OF_LINE', '\n'.join(screen_rows(screen).values()))
        self.ui.key(ord('w'), 24)
        self.ui.focus = 2
        screen = self.draw((24, 100))
        self.assertIn('START_OF_LINE', '\n'.join(screen_rows(screen).values()))
        self.ui.key(ord(']'), 24)
        self.assertEqual(self.ui.horizontal, 8)
        screen = self.draw((24, 100))
        rows = '\n'.join(screen_rows(screen).values())
        self.assertNotIn('START_OF_LINE', rows)
        self.assertIn('_LINE', rows)

    def test_conversation_lines_strips_markdown_markers_for_compatibility(self):
        turn = {'inputs': ['问题'], 'answers': ['**回答** 与 `code`'], 'status': 'completed'}
        text = '\n'.join(line for line, _ in conversation_lines(turn, 20))
        self.assertIn('问题', text)
        self.assertIn('回答 与 code', text)
        self.assertNotIn('**', text)
        self.assertEqual(text_of(conversation_runs(turn, 20))[2], '问题')


if __name__ == '__main__':
    unittest.main()
