from types import SimpleNamespace

import pytest

import Aventa_HFT_Pro_v11_0_2027 as app


class FakeWidget:
    def __init__(self, widget_class, master=None, orient=None):
        self.widget_class = widget_class
        self.master = master
        self.orient = orient
        self.children = []
        self.scroll_calls = []
        if master is not None:
            master.children.append(self)

    def winfo_class(self):
        return self.widget_class

    def winfo_children(self):
        return self.children

    def cget(self, key):
        if key == "orient":
            return self.orient
        raise KeyError(key)

    def yview_scroll(self, units, mode):
        self.scroll_calls.append((units, mode))


@pytest.mark.parametrize(
    ("delta", "button", "expected_units"),
    [
        (120, None, -1),
        (-120, None, 1),
        (0, 4, -1),
        (0, 5, 1),
    ],
)
def test_mousewheel_scrolls_canvas_under_pointer(delta, button, expected_units):
    canvas = FakeWidget("Canvas")
    content = FakeWidget("TFrame", canvas)
    label = FakeWidget("TLabel", content)
    event = SimpleNamespace(widget=label, delta=delta, num=button)

    result = app.HFTProGUI._on_mousewheel_scroll(SimpleNamespace(), event)

    assert result == "break"
    assert canvas.scroll_calls == [(expected_units, "units")]


def test_mousewheel_over_vertical_scrollbar_scrolls_associated_canvas():
    container = FakeWidget("TFrame")
    canvas = FakeWidget("Canvas", container)
    scrollbar = FakeWidget("TScrollbar", container, orient="vertical")
    event = SimpleNamespace(widget=scrollbar, delta=0, num=5)

    result = app.HFTProGUI._on_mousewheel_scroll(SimpleNamespace(), event)

    assert result == "break"
    assert canvas.scroll_calls == [(1, "units")]


def test_native_treeview_wheel_is_not_scrolled_twice():
    canvas = FakeWidget("Canvas")
    tree = FakeWidget("Treeview", canvas)
    event = SimpleNamespace(widget=tree, delta=-120, num=None)

    result = app.HFTProGUI._on_mousewheel_scroll(SimpleNamespace(), event)

    assert result is None
    assert canvas.scroll_calls == []
