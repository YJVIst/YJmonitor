#![forbid(unsafe_code)]
pub mod config;
pub mod connection;
pub mod country;
pub mod monitor;
mod temperature;
pub mod transport_queue;
mod virtualization;
pub mod wire;
pub type Result<T> = std::result::Result<T, &'static str>;
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

pub mod management;
