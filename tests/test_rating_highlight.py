"""The weekly hero stays visible below a complete top ten, without duplication."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw
import rating


def sample(hero_rank=15, nickname='WeeklyHero'):
    now, old = [], []
    for rank in range(1, 16):
        player = dict(playerId=str(rank), nickname=nickname if rank == hero_rank else f'Player{rank:02d}',
                      elo=3200 - rank * 50, rank=rank, country='ru')
        now.append(player)
        old.append(dict(player, elo=player['elo'] - (300 if rank == hero_rank else 5)))
    return rating.weekly_stats(now, old)


def render(stats, **kwargs):
    calls = []
    original = ImageDraw.ImageDraw.text
    def record(draw, xy, text, *args, **kw):
        if kw.get('anchor') == 'lm' and 230 <= xy[1] < 650:
            calls.append((xy, text, draw.textbbox(xy, text, font=kw['font'], anchor='lm')))
        return original(draw, xy, text, *args, **kw)
    with patch.object(ImageDraw.ImageDraw, 'text', record):
        png = rating.render_card(stats, 'Неделя 31 октября – 7 ноября 2026', **kwargs)
    return png, calls


class RatingHighlightTests(unittest.TestCase):
    def test_outside_hero_is_after_all_ten_leaders_with_actual_rank_elo_and_delta(self):
        png, calls = render(sample())
        self.assertEqual(Image.open(io.BytesIO(png)).size, (1280, 720))
        names = [(xy, text) for xy, text, _ in calls if xy[0] == 112]
        self.assertEqual([text for _, text in names], [f'Player{i:02d}' for i in range(1, 11)] + ['WeeklyHero'])
        hero_y = names[-1][0][1]
        self.assertGreater(hero_y, names[-2][0][1])
        line = [text for xy, text, _ in calls if xy[1] == hero_y]
        self.assertEqual(line, ['15', 'WeeklyHero', '2450', '+300'])
        self.assertEqual(sum(text == '…' for _, text, _ in calls), 1)
        self.assertTrue(all(box[1] >= 230 and box[3] < 650 for _, _, box in calls))

    def test_hero_inside_top_ten_is_not_duplicated_and_keeps_existing_spacing(self):
        _, calls = render(sample(hero_rank=5))
        names = [(xy, text) for xy, text, _ in calls if xy[0] == 112]
        self.assertEqual(len(names), 10)
        self.assertEqual(sum(text == 'WeeklyHero' for _, text in names), 1)
        self.assertEqual(names[-1][0][1], 610)
        self.assertFalse(any(text == '…' for _, text, _ in calls))

    def test_no_growth_needs_no_extra_row(self):
        stats = sample()
        stats['gainers'] = []
        _, calls = render(stats)
        self.assertEqual(sum(xy[0] == 112 for xy, _, _ in calls), 10)
        self.assertFalse(any(text == '…' for _, text, _ in calls))

    def test_portrait_and_long_nickname_stay_within_table(self):
        avatar = io.BytesIO()
        Image.new('RGB', (100, 100), (100, 120, 160)).save(avatar, format='PNG')
        _, calls = render(sample(nickname='VeryLongWeeklyHeroNickname' * 5), portrait=avatar.getvalue())
        names = [(xy, text, box) for xy, text, box in calls if xy[0] == 112]
        self.assertEqual(len(names), 11)
        self.assertLessEqual(names[-1][2][2], 502)
        self.assertLess(names[-1][2][3], 650)


if __name__ == '__main__':
    unittest.main()
