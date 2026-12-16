//! 版本号解析与比较：移植自主程序 `core/update_service.py` 的
//! `_parse_version` / `_compare_versions` 规则。

const PRE_RELEASE_ORDER: [(&str, i32); 3] = [("alpha", -3), ("beta", -2), ("rc", -1)];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedVersion {
    pub nums: Vec<u64>,
    pub pre_release: i32,
    pub pre_release_num: u64,
}

pub fn parse_version(version_str: &str) -> Option<ParsedVersion> {
    let lowered = version_str.trim_start_matches('v').to_lowercase();
    let (main_part, pre_part) = if let Some((main, pre)) = lowered.split_once(" · ") {
        (main, pre.to_string())
    } else if let Some((main, pre)) = lowered.split_once(' ') {
        (main, pre.to_string())
    } else {
        match PRE_RELEASE_ORDER
            .iter()
            .find_map(|(keyword, _)| lowered.find(keyword).map(|idx| (keyword, idx)))
        {
            Some((_, idx)) => (&lowered[..idx], lowered[idx..].to_string()),
            None => (lowered.as_str(), String::new()),
        }
    };

    let mut nums = Vec::new();
    let mut digits = String::new();
    for ch in main_part.chars() {
        if ch.is_ascii_digit() {
            digits.push(ch);
        } else if !digits.is_empty() {
            nums.push(digits.parse::<u64>().ok()?);
            digits.clear();
        }
    }
    if !digits.is_empty() {
        nums.push(digits.parse::<u64>().ok()?);
    }
    if nums.is_empty() {
        return None;
    }

    let mut pre_release = 0;
    let mut pre_release_num = 0;
    for (keyword, value) in PRE_RELEASE_ORDER {
        if let Some(idx) = pre_part.find(keyword) {
            pre_release = value;
            let after = pre_part[idx + keyword.len()..].trim_start();
            let digits: String = after.chars().take_while(|c| c.is_ascii_digit()).collect();
            if !digits.is_empty() {
                pre_release_num = digits.parse::<u64>().ok()?;
            }
            break;
        }
    }

    Some(ParsedVersion {
        nums,
        pre_release,
        pre_release_num,
    })
}

/// 返回 0 表示相同，1 表示 current 更新，-1 表示 current 更旧；
/// 任一版本无法解析时返回 None。
pub fn compare_versions(current: &str, latest: &str) -> Option<i32> {
    let mut current = parse_version(current)?;
    let mut latest = parse_version(latest)?;
    let max_len = current.nums.len().max(latest.nums.len());
    current.nums.resize(max_len, 0);
    latest.nums.resize(max_len, 0);

    for (left, right) in current.nums.iter().zip(latest.nums.iter()) {
        if left > right {
            return Some(1);
        }
        if left < right {
            return Some(-1);
        }
    }
    if current.pre_release != latest.pre_release {
        return Some(if current.pre_release > latest.pre_release {
            1
        } else {
            -1
        });
    }
    if current.pre_release_num != latest.pre_release_num {
        return Some(if current.pre_release_num > latest.pre_release_num {
            1
        } else {
            -1
        });
    }
    Some(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_version_reads_basic_and_v_prefixed_versions() {
        assert_eq!(
            parse_version("1.0.0"),
            Some(ParsedVersion {
                nums: vec![1, 0, 0],
                pre_release: 0,
                pre_release_num: 0,
            })
        );
        let prefixed = parse_version("v2.1.3").unwrap();
        assert_eq!(prefixed.nums, vec![2, 1, 3]);
        assert_eq!(prefixed.pre_release, 0);
        assert_eq!(prefixed.pre_release_num, 0);
    }

    #[test]
    fn parse_version_recognizes_prerelease_keywords_and_numbers() {
        let alpha = parse_version("1.0.0-alpha").unwrap();
        assert_eq!((alpha.pre_release, alpha.pre_release_num), (-3, 0));
        let alpha2 = parse_version("1.0.0-alpha2").unwrap();
        assert_eq!((alpha2.pre_release, alpha2.pre_release_num), (-3, 2));
        let beta1 = parse_version("1.0.0-beta1").unwrap();
        assert_eq!((beta1.pre_release, beta1.pre_release_num), (-2, 1));
        let rc3 = parse_version("1.0.0-rc3").unwrap();
        assert_eq!((rc3.pre_release, rc3.pre_release_num), (-1, 3));
    }

    #[test]
    fn parse_version_accepts_dot_and_space_separators() {
        let dot = parse_version("1.0.0 · Beta1").unwrap();
        assert_eq!(dot.nums, vec![1, 0, 0]);
        assert_eq!((dot.pre_release, dot.pre_release_num), (-2, 1));
        let space = parse_version("1.0.0 RC2").unwrap();
        assert_eq!(space.nums, vec![1, 0, 0]);
        assert_eq!((space.pre_release, space.pre_release_num), (-1, 2));
    }

    #[test]
    fn parse_version_rejects_unparseable_versions() {
        assert_eq!(parse_version(""), None);
        assert_eq!(parse_version("dev"), None);
        assert_eq!(parse_version("未知版本"), None);
        assert_eq!(compare_versions("dev", "1.0.0"), None);
        assert_eq!(compare_versions("1.0.0", "unknown"), None);
    }

    #[test]
    fn compare_versions_orders_numeric_and_prerelease_parts() {
        assert_eq!(compare_versions("1.0.0", "1.0.0"), Some(0));
        assert_eq!(compare_versions("1.0", "1.0.0"), Some(0));
        assert_eq!(compare_versions("1.0.0", "2.0.0"), Some(-1));
        assert_eq!(compare_versions("1.0.0", "1.1.0"), Some(-1));
        assert_eq!(compare_versions("1.0.0", "1.0.1"), Some(-1));
        assert_eq!(compare_versions("2.0.0", "1.0.0"), Some(1));
        assert_eq!(compare_versions("1.0.0-alpha", "1.0.0-beta"), Some(-1));
        assert_eq!(compare_versions("1.0.0-beta", "1.0.0-rc"), Some(-1));
        assert_eq!(compare_versions("1.0.0-rc", "1.0.0"), Some(-1));
        assert_eq!(compare_versions("1.0.0-alpha2", "1.0.0-alpha1"), Some(1));
        assert_eq!(compare_versions("1.0.0-beta1", "1.0.0-beta2"), Some(-1));
    }
}
