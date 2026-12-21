import math
import random

import pytest

from app.services.user_service import rounding_floor


@pytest.mark.parametrize("line", [0.02, 0.03, 0.05, 0.1, 0.25, 0.5, 0.9, 1.0, 0.025])
def test_the_floor_is_the_first_float_that_rounds_onto_the_line(line):
    floor = rounding_floor(line)

    assert round(floor, 2) >= line
    assert round(math.nextafter(floor, -math.inf), 2) < line


def test_comparing_with_the_floor_lists_the_same_scores_as_rounding_each():
    rng = random.Random(41)
    line = 0.02
    floor = rounding_floor(line)
    edge = 0.015
    scores = [rng.random() for _ in range(20_000)]
    scores += [edge + step * 1e-18 for step in range(-2000, 2000)]
    scores += [math.nextafter(edge, 0), edge, math.nextafter(edge, 1)]

    for score in scores:
        assert (score >= floor) == (round(score, 2) >= line)
