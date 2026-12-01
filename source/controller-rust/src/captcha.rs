//! Session-bound, single-use login challenges. Only the rasterized image leaves the server.
use crate::{auth, core::*};
use base64::{Engine, engine::general_purpose::STANDARD};
use image::{GrayImage, ImageEncoder, Luma, codecs::png::PngEncoder};
use serde::Deserialize;
use serde_json::json;

const ALPHABET: &[u8; 16] = b"234679ACDEFHJKPR";
const GLYPHS: [[u8; 7]; 16] = [
    [14, 17, 1, 2, 4, 8, 31],
    [30, 1, 1, 14, 1, 1, 30],
    [2, 6, 10, 18, 31, 2, 2],
    [6, 8, 16, 30, 17, 17, 14],
    [31, 1, 2, 4, 8, 8, 8],
    [14, 17, 17, 15, 1, 2, 12],
    [14, 17, 17, 31, 17, 17, 17],
    [14, 17, 16, 16, 16, 17, 14],
    [30, 17, 17, 17, 17, 17, 30],
    [31, 16, 16, 30, 16, 16, 31],
    [31, 16, 16, 30, 16, 16, 16],
    [17, 17, 17, 31, 17, 17, 17],
    [7, 2, 2, 2, 2, 18, 12],
    [17, 18, 20, 24, 20, 18, 17],
    [30, 17, 17, 30, 16, 16, 16],
    [30, 17, 17, 30, 20, 18, 17],
];

#[derive(Clone)]
pub struct Challenge {
    pub id: String,
    answer: [u8; 6],
    expires: i64,
}
impl Challenge {
    #[cfg(test)]
    pub(crate) fn test_answer(&self) -> String {
        String::from_utf8(self.answer.to_vec()).unwrap()
    }
    pub fn matches(&self, id: &str, input: &str, at: i64) -> bool {
        use subtle::ConstantTimeEq;
        self.expires > at
            && self.id == id
            && input.len() == self.answer.len()
            && bool::from(self.answer.ct_eq(input.to_ascii_uppercase().as_bytes()))
    }
}

fn generate() -> ApiResult<(Challenge, String)> {
    let mut random = [0u8; 96];
    getrandom::fill(&mut random).map_err(|_| ApiError::internal())?;
    let width = 216;
    let height = 64;
    let mut img = GrayImage::from_pixel(width, height, Luma([246]));
    let mut answer = [0; 6];
    for (index, glyph) in random[..48].as_chunks::<8>().0.iter().enumerate() {
        let symbol = (glyph[0] % 16) as usize;
        answer[index] = ALPHABET[symbol];
        let x0 = 5 + index as u32 * 35 + (glyph[1] % 4) as u32;
        let y0 = 10.0 + f32::from(glyph[2] % 9);
        let shear = (f32::from(glyph[3]) / 255.0 - 0.5) * 0.31;
        let tilt = (f32::from(glyph[4]) / 255.0 - 0.5) * 0.27;
        let scale_x = 4.3 + f32::from(glyph[5]) / 255.0;
        let scale_y = 5.0 + f32::from(glyph[6]) / 255.0;
        let phase = f32::from(glyph[7]) / 37.0;
        for y in 3..height - 3 {
            let dy = y as f32 - y0;
            let drift = shear * (dy - 18.0) + 1.5 * (dy * 0.15 + phase).sin();
            for x in x0.saturating_sub(4)..(x0 + 32).min(width) {
                let dx = x as f32 - x0 as f32;
                let col = ((dx - drift) / scale_x).floor() as i32;
                let row = ((dy - tilt * (dx - 12.0)) / scale_y).floor() as i32;
                if (0..5).contains(&col)
                    && (0..7).contains(&row)
                    && GLYPHS[symbol][row as usize] & (16 >> col) != 0
                {
                    img.put_pixel(x, y, Luma([32 + glyph[4] % 35]));
                }
            }
        }
    }
    for curve in random[48..60].as_chunks::<4>().0 {
        for x in 0..width {
            let y = 13.0
                + f32::from(curve[0] % 37)
                + (7.0 + f32::from(curve[1] % 9))
                    * (x as f32 * (0.016 + f32::from(curve[2]) / 20000.0) + f32::from(curve[3]))
                        .sin();
            img.put_pixel(x, y.clamp(0.0, (height - 1) as f32) as u32, Luma([155]));
        }
    }
    for dot in random[60..].as_chunks::<2>().0 {
        let x = u32::from(dot[0]) * (width - 1) / 255;
        let y = u32::from(dot[1]) * (height - 1) / 255;
        img.put_pixel(x, y, Luma([150]));
    }
    let mut png = Vec::new();
    PngEncoder::new(&mut png)
        .write_image(img.as_raw(), width, height, image::ExtendedColorType::L8)
        .map_err(|_| ApiError::internal())?;
    Ok((
        Challenge {
            id: token(),
            answer,
            expires: now() + 120,
        },
        STANDARD.encode(png),
    ))
}

pub async fn issue(app: &App, c: &Context) -> ApiResult<ApiReply> {
    let (session, slot) = {
        let mut i = app.lock();
        let session = app.guard(&mut i, c, false, true)?;
        if i.auth.login_captcha_disabled {
            return Ok(ApiReply::ok(json!({"enabled":false})));
        }
        i.request(&format!("captcha:{}", c.ip), 20)?;
        let slot = app
            .0
            .captcha_slots
            .clone()
            .try_acquire_owned()
            .map_err(|_| ApiError::rate("图形验证码生成繁忙，请稍后换一张", 1))?;
        (session, slot)
    };
    let (challenge, image) = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        generate()
    })
    .await
    .map_err(|_| ApiError::internal())??;
    let mut i = app.lock();
    if i.auth.login_captcha_disabled {
        return Ok(ApiReply::ok(json!({"enabled":false})));
    }
    let live = i
        .sessions
        .get_mut(&session.id)
        .ok_or_else(|| ApiError::new(401, "登录页面已过期，请重新打开"))?;
    let id = challenge.id.clone();
    live.captcha = Some(challenge);
    Ok(ApiReply::ok(json!({"enabled":true,"id":id,"image":image})))
}

pub fn setting(app: &App, i: &mut Inner, c: &Context, body: &[u8]) -> ApiResult<ApiReply> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Input {
        enabled: bool,
    }
    app.guard(i, c, true, true)?;
    auth::require_elevated(i, c)?;
    let v: Input = decode(body)?;
    if i.auth.login_captcha_disabled == v.enabled {
        let mut next = i.auth.clone();
        next.login_captcha_disabled = !v.enabled;
        auth::save_auth(app, i, next)?;
        for session in i.sessions.values_mut() {
            session.captcha = None;
        }
        app.record(
            i,
            "login_captcha_changed",
            if v.enabled { "启用" } else { "关闭" },
        );
    }
    Ok(ApiReply::ok(json!({"enabled":v.enabled})))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn image_is_png_and_challenge_expires() {
        let (c, image) = generate().unwrap();
        let png = STANDARD.decode(image).unwrap();
        let image = image::load_from_memory_with_format(&png, image::ImageFormat::Png).unwrap();
        assert_eq!((image.width(), image.height()), (216, 64));
        assert!(c.matches(&c.id, &c.test_answer(), c.expires - 1));
        assert!(!c.matches(&c.id, &c.test_answer(), c.expires));
        assert!(!c.matches("another", &c.test_answer(), now()));
    }
}
