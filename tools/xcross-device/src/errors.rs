use serde::Serialize;
use serde_json::Value;

pub mod exit_code {
    pub const OK: i32 = 0;
    pub const GENERAL_ERROR: i32 = 1;
    pub const NO_DEVICE: i32 = 10;
    pub const DRIVER_AMDS_ERROR: i32 = 11;
    pub const PAIR_OR_DEVMODE_ERROR: i32 = 12;
    pub const SIGNING_ERROR: i32 = 13;
    pub const DDI_OR_TUNNEL_ERROR: i32 = 14;
    pub const APP_CRASHED: i32 = 20;
}

#[derive(Debug)]
pub struct AppError {
    pub code: i32,
    pub message: String,
    pub hint: Option<String>,
    pub details: Option<Value>,
}

impl AppError {
    pub fn new(code: i32, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            hint: None,
            details: None,
        }
    }

    pub fn with_hint(mut self, hint: impl Into<String>) -> Self {
        self.hint = Some(hint.into());
        self
    }

    pub fn with_details(mut self, details: Value) -> Self {
        self.details = Some(details);
        self
    }

    pub fn from_idevice(err: idevice::IdeviceError, fallback: i32) -> Self {
        let msg = err.to_string();
        let low = msg.to_lowercase();
        if low.contains("connection refused") || low.contains("usbmux") || low.contains("10061") {
            return Self::new(
                exit_code::DRIVER_AMDS_ERROR,
                format!("无法连接 usbmuxd (127.0.0.1:27015): {msg}"),
            )
            .with_hint("请确认已安装 Apple Devices / iTunes 且 'Apple Mobile Device Service' 服务正在运行。");
        }
        if low.contains("device not found") || low.contains("no device") {
            return Self::new(exit_code::NO_DEVICE, format!("未检测到已连接的 iOS 设备: {msg}"))
                .with_hint("请检查 USB 数据线连接并解锁 iPad/iPhone。");
        }
        if low.contains("pair")
            || low.contains("trust")
            || low.contains("passcode")
            || low.contains("password")
            || low.contains("developer mode")
        {
            return Self::new(
                exit_code::PAIR_OR_DEVMODE_ERROR,
                format!("配对或开发者模式未就绪: {msg}"),
            )
            .with_hint("请在 iPad/iPhone 解锁并点击「信任此电脑」，并在「设置 → 隐私与安全性 → 开发者模式」中开启开发者模式。");
        }
        if low.contains("ddi")
            || low.contains("image")
            || low.contains("tunnel")
            || low.contains("rsd")
            || low.contains("coredevice")
        {
            return Self::new(
                exit_code::DDI_OR_TUNNEL_ERROR,
                format!("DDI 镜像或 iOS 17+ RSD 隧道异常: {msg}"),
            )
            .with_hint("请先执行 prepare / mount-ddi（iOS 17+ 首次挂载 Personalized DDI 需联网访问 Apple TSS）。");
        }
        Self::new(fallback, msg)
    }

    pub fn to_json_value(&self) -> Value {
        let mut map = serde_json::Map::new();
        map.insert("ok".into(), Value::Bool(false));
        map.insert("exit_code".into(), Value::Number(self.code.into()));
        map.insert("error".into(), Value::String(self.message.clone()));
        if let Some(h) = &self.hint {
            map.insert("hint".into(), Value::String(h.clone()));
        }
        if let Some(d) = &self.details {
            map.insert("details".into(), d.clone());
        }
        Value::Object(map)
    }
}

#[derive(Debug, Serialize)]
pub struct CommandEnvelope {
    pub ok: bool,
    pub command: String,
    pub exit_code: i32,
    pub data: Value,
}
