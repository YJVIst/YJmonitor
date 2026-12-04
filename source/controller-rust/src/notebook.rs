use crate::core::*;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{collections::BTreeMap, io::ErrorKind, path::Path};
use zeroize::Zeroizing;

pub const FILE: &str = "notebook.json";
const RETENTION: i64 = 30 * 86400;
const MAX_BODY: usize = 64 * 1024;
// The admin UI formats timestamps with ECMAScript Date.
const MAX_DATE_MS: i64 = 8_640_000_000_000_000;
const MAX_NOTES: usize = 512;
const MAX_SEALED: usize = 4 * 1024 * 1024;
// JSON escaping can expand one input byte to six bytes.
pub const REQUEST_LIMIT: usize = 6 * MAX_BODY + 4096;

pub type Book = BTreeMap<String, Entry>;
#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Entry {
    revision: String,
    updated: i64,
    pinned: bool,
    deleted: Option<i64>,
    sealed: String,
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Text {
    title: String,
    body: String,
}
impl Text {
    fn validate(&self) -> ApiResult<()> {
        if self.title.chars().count() > 120 || self.title.chars().any(char::is_control) {
            return Err(ApiError::new(400, "标题限 120 个字符且须为单行"));
        }
        if self.body.len() > MAX_BODY || self.body.contains('\0') {
            return Err(ApiError::new(400, "正文限 64 KiB，不能包含空字符"));
        }
        Ok(())
    }
}
#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "lowercase", deny_unknown_fields)]
enum Action {
    Save {
        title: String,
        body: String,
        pinned: bool,
    },
    Trash,
    Restore,
    Purge,
}
#[derive(Deserialize)]
struct Change {
    revision: Option<String>,
    mutation: String,
    #[serde(flatten)]
    action: Action,
}
fn valid_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
fn conflict() -> ApiError {
    ApiError::new(409, "这篇笔记已在其他位置修改")
}
fn label(id: &str) -> String {
    format!("notebook:{id}")
}
impl Entry {
    fn text(&self, app: &App, id: &str) -> ApiResult<Text> {
        let raw = app
            .unseal(&label(id), &self.sealed)
            .map_err(|_| ApiError::new(500, "笔记解密失败"))?;
        let text: Text = serde_json::from_slice(&raw).map_err(|_| ApiError::internal())?;
        text.validate()?;
        Ok(text)
    }
    fn public(&self, app: &App, id: &str) -> ApiResult<Value> {
        let text = self.text(app, id)?;
        Ok(
            json!({"id":id,"revision":self.revision,"updated":self.updated,"deleted":self.deleted,
            "pinned":self.pinned,"title":text.title,"body":text.body}),
        )
    }
    fn expired(&self, time: i64) -> bool {
        self.deleted.is_some_and(|d| d <= time - RETENTION)
    }
}
fn capacity(book: &Book) -> ApiResult<()> {
    if book.len() > MAX_NOTES || book.values().map(|n| n.sealed.len()).sum::<usize>() > MAX_SEALED {
        return Err(ApiError::new(413, "记事本容量已满，请清理回收站或缩短正文"));
    }
    Ok(())
}
pub fn load(dir: &Path) -> Result<Book, &'static str> {
    match read_json(&dir.join(FILE)) {
        Ok(book) => Ok(book),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(Book::new()),
        Err(_) => Err("notebook state unavailable"),
    }
}
pub fn validate(app: &App, book: &Book) -> ApiResult<()> {
    capacity(book)?;
    for (id, note) in book {
        if !valid_id(id)
            || !valid_id(&note.revision)
            || !(1..=MAX_DATE_MS).contains(&note.updated)
            || note
                .deleted
                .is_some_and(|d| !(1..=MAX_DATE_MS / 1000).contains(&d))
        {
            return Err(ApiError::new(400, "笔记记录无效"));
        }
        note.text(app, id)?;
    }
    Ok(())
}
pub fn rewrap(app: &App, master: &[u8], book: &mut Book) -> ApiResult<()> {
    capacity(book)?;
    for (id, note) in book.iter_mut() {
        crate::backup::rewrap(app, master, &label(id), &mut note.sealed)?;
    }
    validate(app, book)?;
    book.retain(|_, note| !note.expired(now()));
    Ok(())
}
fn commit(app: &App, inner: &mut Inner, next: Book) -> ApiResult<()> {
    capacity(&next)?;
    atomic_json(&app.0.dir.join(FILE), &next).map_err(|_| ApiError::internal())?;
    inner.notebook = next;
    Ok(())
}
pub fn cleanup(app: &App) {
    let mut i = app.lock();
    let time = now();
    if i.notebook.values().any(|n| n.expired(time)) {
        let mut next = i.notebook.clone();
        next.retain(|_, n| !n.expired(time));
        if commit(app, &mut i, next).is_err() {
            eprintln!("notebook trash cleanup failed");
        }
    }
}
pub fn api(app: &App, i: &mut Inner, c: &Context, body: &[u8]) -> ApiResult<ApiReply> {
    app.guard(i, c, true, c.method != "GET")?;
    let path = "/api/admin/notes";
    let time = now();
    if c.method == "GET" && c.path == path {
        let notes = i
            .notebook
            .iter()
            .filter(|(_, n)| !n.expired(time))
            .map(|(id, n)| n.public(app, id))
            .collect::<ApiResult<Vec<_>>>()?;
        return Ok(ApiReply::ok(json!({"notes":notes})));
    }
    let id = c
        .path
        .strip_prefix("/api/admin/notes/")
        .filter(|id| valid_id(id))
        .ok_or_else(|| ApiError::new(404, "笔记不存在"))?;
    if c.method != "POST" {
        return Err(ApiError::new(405, "请求方法不正确"));
    }
    let change: Change = decode(body)?;
    if !valid_id(&change.mutation) || change.revision.as_deref() == Some(&change.mutation) {
        return Err(ApiError::new(400, "笔记版本无效"));
    }
    let current = i.notebook.get(id).filter(|n| !n.expired(time));
    if let Some(n) = current
        && n.revision == change.mutation
    {
        return Ok(ApiReply::ok(json!({"note":n.public(app,id)?})));
    }
    if current.map(|n| &n.revision) != change.revision.as_ref() {
        return Err(conflict());
    }
    let mut next = i.notebook.clone();
    next.retain(|_, n| !n.expired(time));
    match change.action {
        Action::Save {
            title,
            body,
            pinned,
        } => {
            if current.is_some_and(|n| n.deleted.is_some()) {
                return Err(conflict());
            }
            let text = Text { title, body };
            text.validate()?;
            let raw = Zeroizing::new(serde_json::to_vec(&text).map_err(|_| ApiError::internal())?);
            let sealed = app
                .seal(&label(id), &raw)
                .map_err(|_| ApiError::internal())?;
            next.insert(
                id.into(),
                Entry {
                    revision: change.mutation,
                    updated: chrono::Utc::now().timestamp_millis(),
                    pinned,
                    deleted: None,
                    sealed,
                },
            );
        }
        action => {
            let n = next.get_mut(id).ok_or_else(conflict)?;
            match action {
                Action::Trash if n.deleted.is_none() => n.deleted = Some(time),
                Action::Restore if n.deleted.is_some() => n.deleted = None,
                Action::Purge if n.deleted.is_some() => {
                    next.remove(id);
                    commit(app, i, next)?;
                    return Ok(ApiReply::ok(json!({"note":null})));
                }
                _ => return Err(conflict()),
            }
            n.revision = change.mutation;
        }
    }
    let result = next[id].public(app, id)?;
    commit(app, i, next)?;
    Ok(ApiReply::ok(json!({"note":result})))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn retention_and_text_boundaries() {
        let n = Entry {
            revision: "a".repeat(32),
            updated: 1000,
            pinned: false,
            deleted: Some(1),
            sealed: String::new(),
        };
        assert!(!n.expired(RETENTION));
        assert!(n.expired(RETENTION + 1));
        let mut t = Text {
            title: "记".repeat(120),
            body: "x".repeat(MAX_BODY),
        };
        assert!(t.validate().is_ok());
        t.body.push('a');
        assert!(t.validate().is_err());
        assert!(!valid_id("../notebook.json"));
    }
}
