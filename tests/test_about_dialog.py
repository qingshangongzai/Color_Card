"""关于对话框布局测试

验证六语言下窗口按内容收缩、版本与标语层级、按钮双行排布，
以及致谢文案不被截断。
"""

# 第三方库导入
import pytest
from PySide6.QtCore import Qt

# 项目模块导入
from dialogs.about_dialog import AboutDialog
from utils import get_locale_manager, set_language
from version import version_manager

LANGUAGES = ('HY_JT', 'HY_FT', 'EN_US', 'JA_JP', 'FR_FR', 'RU_RU')
CONTENT_LEFT = 20
CONTENT_RIGHT = 620


@pytest.fixture
def restore_language():
    """测试结束后恢复原语言"""
    original = get_locale_manager().get_current_language()
    yield
    set_language(original)


@pytest.mark.parametrize('language', LANGUAGES)
def test_about_dialog_layout(qtbot, restore_language, language):
    """六语言下布局稳定且不溢出"""
    set_language(language)
    dialog = AboutDialog()
    qtbot.addWidget(dialog)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dialog.show()

    assert dialog.width() == 640
    assert dialog.height() < 620
    assert dialog.height() >= dialog.minimumSizeHint().height()

    assert dialog.name_label.font().pixelSize() == 24
    assert dialog.tagline_label.font().pixelSize() == 15
    assert dialog.version_label.font().pixelSize() == 12
    assert dialog.version_label.text() == version_manager.get_display_version()

    assert dialog.thanks_label.height() == dialog.thanks_label.sizeHint().height()

    buttons = [
        dialog.website_button,
        dialog.homepage_button,
        dialog.project_button,
        dialog.tutorial_button,
        dialog.license_button,
        dialog.agreement_button,
    ]
    for button in buttons:
        assert button.geometry().left() >= CONTENT_LEFT
        assert button.geometry().right() <= CONTENT_RIGHT
        assert button.height() == 32

    first_row_top = buttons[0].geometry().top()
    second_row_top = buttons[3].geometry().top()
    assert first_row_top < second_row_top
    assert all(button.geometry().top() == first_row_top for button in buttons[:3])
    assert all(button.geometry().top() == second_row_top for button in buttons[3:])


def test_dev_labels_justified(qtbot, restore_language):
    """中文开发信息标签两端对齐到同一宽度"""
    set_language('HY_JT')
    dialog = AboutDialog()
    qtbot.addWidget(dialog)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dialog.show()

    widths = {label.width() for label in dialog._dev_labels}
    assert len(widths) == 1
