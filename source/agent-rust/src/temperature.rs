use crate::{monitor::read_text, wire::valid_cpu_temperature};
use std::{fs, path::Path};

fn celsius(path: &Path) -> Option<f64> {
    let raw = read_text(path, 32).ok()?;
    let value = f64::from(raw.trim().parse::<i32>().ok()?) / 1000.0;
    valid_cpu_temperature(value).then_some(value)
}

fn numbered(label: &str, prefix: &str) -> bool {
    label
        .strip_prefix(prefix)
        .is_some_and(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()))
}

fn chip_temperature(chip: &Path) -> Option<f64> {
    let name = read_text(chip.join("name"), 64).ok()?;
    let driver = name.trim();
    if !matches!(driver, "coretemp" | "k10temp" | "zenpower") {
        return None;
    }
    let mut package: Option<f64> = None;
    let mut cores: Option<f64> = None;
    for entry in fs::read_dir(chip).ok()?.flatten() {
        let file = entry.file_name();
        let Some(channel) = file.to_str().and_then(|f| f.strip_suffix("_label")) else {
            continue;
        };
        if !numbered(channel, "temp") {
            continue;
        }
        let Ok(label) = read_text(entry.path(), 64) else {
            continue;
        };
        let label = label.trim();
        let best = match driver {
            "coretemp" if numbered(label, "Package id ") || numbered(label, "Physical id ") => {
                &mut package
            }
            "coretemp" if numbered(label, "Core ") => &mut cores,
            "k10temp" | "zenpower" if label == "Tdie" => &mut package,
            "k10temp" | "zenpower" if numbered(label, "Tccd") => &mut cores,
            _ => continue,
        };
        if let Some(value) = celsius(&chip.join(format!("{channel}_input"))) {
            *best = Some(best.map_or(value, |old| old.max(value)));
        }
    }
    package.or(cores)
}

pub(super) fn read_cpu_temperature(hwmon: &Path, thermal: &Path) -> Option<f64> {
    let hottest = fs::read_dir(hwmon).ok().and_then(|chips| {
        chips
            .flatten()
            .filter_map(|chip| chip_temperature(&chip.path()))
            .reduce(f64::max)
    });
    hottest.or_else(|| {
        let zones = fs::read_dir(thermal).ok()?;
        zones
            .flatten()
            .filter_map(|entry| {
                let zone = entry.path();
                let kind = read_text(zone.join("type"), 64).ok()?;
                match kind.trim() {
                    "x86_pkg_temp" | "cpu-thermal" | "cpu_thermal" => celsius(&zone.join("temp")),
                    _ => None,
                }
            })
            .reduce(f64::max)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn picks_cpu_sensors_and_rereads_live_values() {
        let root = std::env::temp_dir().join(format!("yj-cpu-temp-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let hw = root.join("hwmon");
        let thermal = root.join("thermal");
        let write = |chip: &Path, fields: &[(&str, &str)]| {
            fs::create_dir_all(chip).unwrap();
            for (key, value) in fields {
                fs::write(chip.join(key), value).unwrap();
            }
        };
        let amd = hw.join("hwmon0");
        let intel = hw.join("hwmon1");
        let read = || read_cpu_temperature(&hw, &thermal);
        write(
            &hw.join("disk"),
            &[
                ("name", "nvme"),
                ("temp1_label", "Composite"),
                ("temp1_input", "72000"),
            ],
        );
        write(
            &thermal.join("board"),
            &[("type", "acpitz"), ("temp", "90000")],
        );
        write(
            &amd,
            &[
                ("name", "k10temp"),
                ("temp1_label", "Tctl"),
                ("temp1_input", "80000"),
            ],
        );
        assert_eq!(read(), None);
        write(
            &thermal.join("cpu"),
            &[("type", "cpu-thermal"), ("temp", "42500")],
        );
        assert_eq!(read(), Some(42.5));
        write(
            &intel,
            &[
                ("name", "coretemp"),
                ("temp1_label", "Package id 0"),
                ("temp1_input", "38000"),
                ("temp2_label", "Core 1"),
                ("temp2_input", "50000"),
            ],
        );
        assert_eq!(read(), Some(38.0));
        write(&amd, &[("temp2_label", "Tdie"), ("temp2_input", "45125")]);
        assert_eq!(read(), Some(45.125));
        write(&amd, &[("temp2_input", "999999")]);
        write(&intel, &[("temp1_input", "invalid")]);
        assert_eq!(read(), Some(50.0));
        fs::remove_dir_all(root).unwrap();
    }
}
