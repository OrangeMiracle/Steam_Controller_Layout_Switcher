use super::{Devices, Handle};
use std::{
    cell::UnsafeCell,
    mem::zeroed,
    ptr::{null, null_mut},
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    Devices::HumanInterfaceDevice::*,
    Foundation::{
        GetLastError, ERROR_IO_PENDING, GENERIC_READ, HANDLE, INVALID_HANDLE_VALUE, WAIT_OBJECT_0,
    },
    Storage::FileSystem::{
        CreateFileW, ReadFile, FILE_FLAG_OVERLAPPED, FILE_SHARE_READ, FILE_SHARE_WRITE,
        OPEN_EXISTING,
    },
    System::{
        Threading::{CreateEventW, WaitForMultipleObjects},
        IO::{CancelIoEx, GetOverlappedResult, OVERLAPPED},
    },
};

#[derive(Clone, Copy)]
pub(super) struct Reading {
    docked: bool,
    level: Option<u8>,
}
impl Reading {
    pub(super) fn label(self) -> String {
        let kind = if self.docked { "底座" } else { "2.4G" };
        match self.level {
            Some(p) => format!("Steam 手柄 {kind} 已连接 · 电量 {p}%"),
            None => format!("Steam 手柄 {kind} 已连接 · 电量未知"),
        }
    }
}

pub(super) struct Slot {
    file: Handle,
    event: Handle,
    io: Box<UnsafeCell<OVERLAPPED>>,
    buffer: Vec<u8>,
    wired: bool,
    docked: bool,
    pending: bool,
    online: bool,
}

impl Slot {
    pub(super) unsafe fn open(meta: HANDLE, path: *const u16, pid: u16) -> Option<Self> {
        let mut data = 0;
        if HidD_GetPreparsedData(meta, &mut data) == 0 {
            return None;
        }
        let mut caps = zeroed();
        let status = HidP_GetCaps(data, &mut caps);
        HidD_FreePreparsedData(data);
        if status != HIDP_STATUS_SUCCESS
            || caps.UsagePage != 0xff00
            || !(5..=1024).contains(&caps.InputReportByteLength)
        {
            return None;
        }
        let file = CreateFileW(
            path,
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            null(),
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            null_mut(),
        );
        if file == INVALID_HANDLE_VALUE {
            return None;
        }
        let file = Handle(file);
        let event = CreateEventW(null(), 1, 0, null());
        if event.is_null() {
            return None;
        }
        let mut io: OVERLAPPED = zeroed();
        io.hEvent = event;
        Some(Self {
            file,
            event: Handle(event),
            io: Box::new(UnsafeCell::new(io)),
            buffer: vec![0; caps.InputReportByteLength as usize],
            wired: pid == 0x1302,
            docked: caps.Usage == 2,
            pending: false,
            online: false,
        })
    }

    // The driver retains both pointers until completion; neither allocation moves.
    fn start(&mut self) -> bool {
        unsafe {
            self.pending = ReadFile(
                self.file.0,
                self.buffer.as_mut_ptr(),
                self.buffer.len() as u32,
                null_mut(),
                self.io.get(),
            ) != 0
                || GetLastError() == ERROR_IO_PENDING;
        }
        self.pending
    }
    fn finish(&mut self) -> Option<usize> {
        let mut n = 0;
        let ok = unsafe { GetOverlappedResult(self.file.0, self.io.get(), &mut n, 1) };
        self.pending = false;
        (ok != 0).then_some(n as usize)
    }
}
impl Drop for Slot {
    fn drop(&mut self) {
        if self.pending {
            unsafe {
                CancelIoEx(self.file.0, self.io.get());
            }
            self.finish();
        }
    }
}

fn level(report: &[u8]) -> Option<u8> {
    match report {
        [0x43, _, pct @ 0..=100, lo, hi, ..] if *pct != 0 || *lo != 0 || *hi != 0 => Some(*pct),
        _ => None,
    }
}

fn connection(report: &[u8]) -> Option<bool> {
    match report {
        [0x79 | 0x46, 1, ..] => Some(false),
        [0x79 | 0x46, 2, ..] => Some(true),
        _ => None,
    }
}

pub(super) fn sample(mut slots: Vec<Slot>, devices: &mut Devices) {
    // The original Windows client measured a 3.502 s battery interval.
    // One deadline across all slots, no background polling or device commands.
    let deadline = Instant::now() + Duration::from_millis(4050);
    slots.truncate(64);
    slots.retain_mut(Slot::start);
    let mut events: Vec<_> = slots.iter().map(|s| s.event.0).collect();
    while !slots.is_empty() && Instant::now() < deadline {
        let remaining = deadline
            .saturating_duration_since(Instant::now())
            .as_millis() as u32;
        let index =
            unsafe { WaitForMultipleObjects(events.len() as u32, events.as_ptr(), 0, remaining) }
                .wrapping_sub(WAIT_OBJECT_0) as usize;
        let Some(slot) = slots.get_mut(index) else {
            break;
        };
        if let Some(n) = slot.finish() {
            let report = &slot.buffer[..n];
            if let Some(p) = level(report) {
                if slot.wired {
                    devices.wired_level = Some(p);
                } else {
                    devices.puck = Some(Reading {
                        docked: slot.docked,
                        level: Some(p),
                    });
                }
                // Keep the other transport eligible within the same time budget.
                slots.retain(|s| {
                    if s.wired {
                        devices.wired_level.is_none()
                    } else {
                        devices.puck.is_none()
                    }
                });
                events.clear();
                events.extend(slots.iter().map(|s| s.event.0));
                continue;
            }
            if let Some(online) = connection(report) {
                slot.online = online;
            }
            if slot.start() {
                continue;
            }
        }
        slots.swap_remove(index);
        events.swap_remove(index);
    }
    if let Some(slot) = slots.iter().find(|s| s.online && !s.wired) {
        devices.puck = Some(Reading {
            docked: slot.docked,
            level: None,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_valid_battery_reports_supply_a_percentage() {
        assert_eq!(level(&[0x43, 0, 91, 1, 16]), Some(91));
        assert_eq!(level(&[0x43, 2, 100, 0, 0]), Some(100));
        assert_eq!(level(&[0x43, 0, 0, 1, 12]), Some(0));
        assert_eq!(level(&[0x43, 0, 0, 0, 0]), None);
        assert_eq!(level(&[0x43, 0, 101, 1, 16]), None);
        assert_eq!(level(&[0x43, 0, 91, 1]), None);
        assert_eq!(level(&[0x42, 0, 91, 1, 16]), None);
    }

    #[test]
    fn receiver_alone_and_unrelated_reports_do_not_confirm_a_link() {
        let mut d = Devices::default();
        d.add(0x1304, None);
        sample(Vec::new(), &mut d);
        assert!(d.label().contains("连接待确认"));
        assert_eq!(connection(&[0x79, 2]), Some(true));
        assert_eq!(connection(&[0x46, 1]), Some(false));
        assert_eq!(connection(&[0x79, 0]), None);
        assert_eq!(connection(&[0x42, 2]), None);
        d.puck = Some(Reading {
            docked: false,
            level: Some(91),
        });
        assert!(d.label().contains("2.4G 已连接 · 电量 91%"));
        assert!(!d.label().contains("待确认"));
        d.puck = Some(Reading {
            docked: true,
            level: None,
        });
        assert!(d.label().contains("底座 已连接"));
        assert!(!d.label().contains('%'));
    }
}
