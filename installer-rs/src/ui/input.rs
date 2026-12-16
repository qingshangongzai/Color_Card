//! 输入框编辑状态：文本、光标、选区与 IME 组合串。

use windows::Win32::UI::Input::Ime::HIMC;

#[derive(Clone, Default)]
pub struct Input {
    pub text: Vec<u16>,
    pub caret: usize,
    pub anchor: Option<usize>,
    pub composing: Vec<u16>,
    pub himc: Option<HIMC>,
}

fn is_low_surrogate(u: u16) -> bool {
    (0xDC00..=0xDFFF).contains(&u)
}

impl Input {
    pub fn selected(&self) -> Option<(usize, usize)> {
        let a = self.anchor?;
        if a == self.caret {
            None
        } else if a < self.caret {
            Some((a, self.caret))
        } else {
            Some((self.caret, a))
        }
    }

    pub fn delete_selection(&mut self) -> bool {
        let Some((a, b)) = self.selected() else {
            return false;
        };
        self.text.drain(a..b);
        self.caret = a;
        self.anchor = None;
        true
    }

    pub fn insert(&mut self, units: &[u16]) {
        self.delete_selection();
        let at = self.caret.min(self.text.len());
        self.text.splice(at..at, units.iter().copied());
        self.caret = at + units.len();
        self.anchor = None;
    }

    fn prev_boundary(&self, i: usize) -> usize {
        if i == 0 {
            return 0;
        }
        if i >= 2 && is_low_surrogate(self.text[i - 1]) && !is_low_surrogate(self.text[i - 2]) {
            i - 2
        } else {
            i - 1
        }
    }

    fn next_boundary(&self, i: usize) -> usize {
        if i >= self.text.len() {
            return self.text.len();
        }
        if i + 1 < self.text.len() && !is_low_surrogate(self.text[i]) && is_low_surrogate(self.text[i + 1])
        {
            i + 2
        } else {
            i + 1
        }
    }

    pub fn backspace(&mut self) {
        if self.delete_selection() {
            return;
        }
        let prev = self.prev_boundary(self.caret);
        if prev < self.caret {
            self.text.drain(prev..self.caret);
            self.caret = prev;
        }
    }

    pub fn delete(&mut self) {
        if self.delete_selection() {
            return;
        }
        let next = self.next_boundary(self.caret);
        if next > self.caret {
            self.text.drain(self.caret..next);
        }
    }

    pub fn move_caret(&mut self, forward: bool, extend: bool) {
        if extend {
            self.anchor.get_or_insert(self.caret);
        } else {
            self.anchor = None;
        }
        self.caret = if forward {
            self.next_boundary(self.caret)
        } else {
            self.prev_boundary(self.caret)
        };
    }

    pub fn home(&mut self, extend: bool) {
        if extend {
            self.anchor.get_or_insert(self.caret);
        } else {
            self.anchor = None;
        }
        self.caret = 0;
    }

    pub fn end(&mut self, extend: bool) {
        if extend {
            self.anchor.get_or_insert(self.caret);
        } else {
            self.anchor = None;
        }
        self.caret = self.text.len();
    }

    pub fn select_all(&mut self) {
        self.anchor = Some(0);
        self.caret = self.text.len();
    }

    pub fn set_caret(&mut self, index: usize, extend: bool) {
        if extend {
            self.anchor.get_or_insert(self.caret);
        } else {
            self.anchor = None;
        }
        self.caret = index.min(self.text.len());
    }

    pub fn select_range(&mut self, start: usize, end: usize) {
        let a = start.min(self.text.len());
        let b = end.min(self.text.len());
        self.anchor = Some(a);
        self.caret = b;
    }

    /// 双击选词：字母/数字/下划线为一类，其余字符（`\\ / : .` 等）各成一类。
    pub fn word_range_at(&self, index: usize) -> (usize, usize) {
        let n = self.text.len();
        if n == 0 {
            return (0, 0);
        }
        let mut i = index.min(n);
        if i == n {
            i = n - 1;
        }
        let is_word = |u: u16| {
            char::from_u32(u as u32)
                .map(|c| c.is_alphanumeric() || c == '_')
                .unwrap_or(false)
        };
        let kind = is_word(self.text[i]);
        let mut a = i;
        while a > 0 && is_word(self.text[a - 1]) == kind {
            a -= 1;
        }
        let mut b = i + 1;
        while b < n && is_word(self.text[b]) == kind {
            b += 1;
        }
        (a, b)
    }

    /// Ctrl+←/→：按词边界移动（字母/数字/下划线为一词，符号各自分隔）。
    pub fn move_word(&mut self, forward: bool, extend: bool) {
        if extend {
            self.anchor.get_or_insert(self.caret);
        } else {
            self.anchor = None;
        }
        let is_word = |u: u16| {
            char::from_u32(u as u32)
                .map(|c| c.is_alphanumeric() || c == '_')
                .unwrap_or(false)
        };
        let n = self.text.len();
        if forward {
            let mut i = self.caret;
            if i < n && is_word(self.text[i]) {
                while i < n && is_word(self.text[i]) {
                    i += 1;
                }
            } else {
                while i < n && !is_word(self.text[i]) {
                    i += 1;
                }
            }
            self.caret = i;
        } else {
            let mut i = self.caret;
            if i > 0 && !is_word(self.text[i - 1]) {
                while i > 0 && !is_word(self.text[i - 1]) {
                    i -= 1;
                }
            } else {
                while i > 0 && is_word(self.text[i - 1]) {
                    i -= 1;
                }
            }
            self.caret = i;
        }
    }

    pub fn selected_units(&self) -> Option<&[u16]> {
        let (a, b) = self.selected()?;
        Some(&self.text[a..b])
    }
}
