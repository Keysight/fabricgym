import pytest

from fabricgym import methodologies as ex


def test_percent_of_range():
    assert ex.percent_of_range([0, 50, 100], 200, 400) == [200, 300, 400]


def test_percent_of_range_rejects_out_of_range():
    with pytest.raises(ex.MethodologyError):
        ex.percent_of_range([101], 0, 1)
    with pytest.raises(ex.MethodologyError):
        ex.percent_of_range([-1], 0, 1)


def test_stepped_rounds_n_up():
    assert ex.stepped(200, 400, 60) == [200, 250, 300, 350, 400]


def test_stepped_single_interval():
    assert ex.stepped(200, 400, 200) == [200, 400]


def test_stepped_degenerate_range():
    assert ex.stepped(200, 200, 10) == [200]


def test_stepped_rejects_bad_arguments():
    with pytest.raises(ex.MethodologyError):
        ex.stepped(400, 200, 10)
    with pytest.raises(ex.MethodologyError):
        ex.stepped(200, 400, 0)
    with pytest.raises(ex.MethodologyError):
        ex.stepped(200, 400, -5)


def test_nearest_supported_tie_goes_low():
    assert ex.nearest_supported(1415, [1410, 1420]) == 1410
    assert ex.nearest_supported(1415, [1420, 1410]) == 1410


def test_nearest_supported_picks_closest():
    assert ex.nearest_supported(1418, [1410, 1420]) == 1420


def test_nearest_supported_rejects_empty():
    with pytest.raises(ex.MethodologyError):
        ex.nearest_supported(5, [])
