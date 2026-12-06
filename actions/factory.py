"""Eylem sisteminin parçalarını (ders defteri, hatırlatıcılar, masaüstü eylemleri, yönlendirici) tek yerde kurar.

main.py yalnızca `build_assistant_tools(cfg, client)` çağırır; parçalar ayrı ayrı test edilebilir kalır.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from actions import windows_api as wa
from actions.desktop import DesktopActions, build_registry
from actions.reminders import Reminders
from actions.router import ActionRouter
from brain.notebook import Notebook
from config import Config

_REVIEW_PROMPT = ("Aşağıda {name}'ın bugünkü ders defteri var. Sesli okunacak kısa bir tekrar yap: bugün hangi konulara "
                  "çalıştığını 3-5 kısa cümlede özetle, en önemli bir-iki noktayı hatırlat ve sonunda tek bir küçük "
                  "tekrar sorusu sor. Markdown, liste, emoji kullanma; yalnızca Türkçe, samimi bir dille yaz.")


_LOCATE_PROMPT = ("Bu bir pencere görüntüsü, {w}x{h} piksel. Tıklanacak öğe: «{what}». Öğenin MERKEZİNİN bu görüntüdeki piksel "
                  "koordinatını yalnızca şu JSON ile ver: {{\"x\": <sayı>, \"y\": <sayı>}}. Emin değilsen ya da görünmüyorsa "
                  "{{\"x\": null, \"y\": null}}. Başka hiçbir şey yazma.")


def parse_point_reply(reply: str, w: int, h: int) -> Optional[Tuple[float, float]]:
    """Modelin {"x":..,"y":..} yanıtını (w x h piksel görüntüde) piksel noktasına çevirir; geçersizse None.
    0-1 arası değerler oran, görüntüden büyük ama <=1000 değerler 0-1000 ölçeği sayılır."""
    m = re.search(r"\{[^{}]*\}", reply or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        x, y = data.get("x"), data.get("y")
        if x is None or y is None:
            return None
        x, y = float(x), float(y)
    except (ValueError, TypeError, AttributeError):
        return None
    if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
        x, y = x * w, y * h
    elif (x > w or y > h) and x <= 1000 and y <= 1000:
        x, y = x * w / 1000.0, y * h / 1000.0
    if not (0 <= x <= w and 0 <= y <= h):
        return None
    return x, y


_NORM_PROMPT = ("Bu bir pencere görüntüsü. Tıklanacak öğe: «{what}». Öğenin merkezini görüntünün sol-üstü (0,0), sağ-altı "
                "(1000,1000) olacak şekilde yalnızca şu JSON ile ver: {{\"x\": <0-1000>, \"y\": <0-1000>}}. Görünmüyorsa "
                "{{\"x\": null, \"y\": null}}.")
_VERIFY_PROMPT = ("Bu küçük görüntüde «{what}» var mı? Varsa merkezini küçük görüntünün sol-üstü (0,0), sağ-altı (1000,1000) "
                  "olacak şekilde ver. Yalnızca JSON: {{\"found\": true/false, \"x\": <0-1000>, \"y\": <0-1000>}}")
CROP_HALF = 130          # doğrulama kırpmasının yarı boyutu (piksel)


def _image_part(b64: str) -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}


def _extract_json(reply: str) -> Optional[dict]:
    m = re.search(r"\{[^{}]*\}", reply or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def crop_around(b64: str, pt: Tuple[float, float], half: int = CROP_HALF) -> Tuple[str, Tuple[int, int], Tuple[int, int]]:
    """Görüntüyü pt çevresinde kırpar: (kırpma_b64, sol-üst köşe, kırpma_boyutu). Doğrulama adımı için."""
    import base64
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
    left = int(max(0, min(img.width - 2 * half, pt[0] - half)))
    top = int(max(0, min(img.height - 2 * half, pt[1] - half)))
    crop = img.crop((left, top, min(img.width, left + 2 * half), min(img.height, top + 2 * half)))
    buf = io.BytesIO()
    crop.save(buf, "JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode("ascii"), (left, top), crop.size


def make_locator(client) -> Callable[[str, str, tuple], Optional[Tuple[float, float]]]:
    """Kademe 3: görüntü modeline (models.vision) sorup hedefin piksel koordinatını alır.

    Tek atışta alınan koordinat yanlış olabilir (ölçülen: yatay doğru, dikey kayabiliyor). Bu yüzden her aday nokta,
    çevresinden kırpılan küçük görüntüde 'hedef gerçekten burada mı' diye DOĞRULANIR ve kırpmadaki konumla inceltilir.
    Doğrulanamayan aday tıklanmaz: yanlış yere tıklamak yerine None döner ('bulamadım')."""
    def ask(text: str, b64: str) -> str:
        from brain.groq_client import AllRestingError

        msgs = [{"role": "user", "content": [{"type": "text", "text": text}, _image_part(b64)]}]
        try:
            return client.chat_vision_once(msgs, max_tokens=300)
        except AllRestingError as exc:                     # dakikalık limit: kısa bekleyip bir kez daha
            time.sleep(min(float(getattr(exc, "wait", 5.0)) + 0.5, 20.0))
            return client.chat_vision_once(msgs, max_tokens=300)

    def norm_point(b64: str, what: str, w: int, h: int) -> Optional[Tuple[float, float]]:
        data = _extract_json(ask(_NORM_PROMPT.format(what=what), b64))
        try:
            if data and data.get("x") is not None and data.get("y") is not None:
                return float(data["x"]) / 1000.0 * w, float(data["y"]) / 1000.0 * h
        except (TypeError, ValueError):
            pass
        return None

    def locate(b64: str, what: str, size: tuple) -> Optional[Tuple[float, float]]:
        w, h = size
        guesses = (lambda: parse_point_reply(ask(_LOCATE_PROMPT.format(w=w, h=h, what=what), b64), w, h),
                   lambda: norm_point(b64, what, w, h))
        for guess in guesses:                                   # piksel sorgusu, olmazsa 0-1000 normalize sorgusu
            pt = guess()
            if pt is None:
                continue
            crop_b64, (cl, ct), (cw, ch) = crop_around(b64, pt)
            data = _extract_json(ask(_VERIFY_PROMPT.format(what=what), crop_b64))
            try:
                if data and data.get("found") and data.get("x") is not None and data.get("y") is not None:
                    return cl + float(data["x"]) / 1000.0 * cw, ct + float(data["y"]) / 1000.0 * ch
            except (TypeError, ValueError):
                pass
        return None

    return locate




@dataclass
class AssistantTools:
    notebook: Optional[Notebook]
    reminders: Reminders
    router: Optional[ActionRouter]
    selection_fn: Optional[object] = None     # (copy: bool) -> seçili/panodaki metin


def build_assistant_tools(cfg: Config, client, shared=None) -> AssistantTools:
    """shared verilirse ön plan web bağlamı (active_web_context, foreground_title) SharedState'e yazılır."""
    name = cfg.app.user_name
    notebook = Notebook(cfg.root_dir / cfg.notes.folder, name, cfg.notes.auto_log) if cfg.notes.enabled else None
    reminders = Reminders()
    router = None
    if cfg.actions.enabled:
        def summarize(text: str) -> str:
            return client.chat_once([
                {"role": "system", "content": _REVIEW_PROMPT.format(name=name)},
                {"role": "user", "content": text},
            ], max_tokens=300)

        desk = DesktopActions(notebook or Notebook(cfg.root_dir / cfg.notes.folder, name, auto_log=False),
                              reminders, cfg.root_dir, summarize, locate=make_locator(client))
        registry = build_registry(desk)

        def plan(messages, tools):
            return client.chat_tools(messages, tools)

        router = ActionRouter(registry, plan, name, windows_fn=wa.list_windows, active_fn=wa.foreground_window,
                              confirm_risky=cfg.actions.confirm_risky,
                              context_cb=(lambda web, title: shared.update(active_web_context=web, foreground_title=title))
                              if shared is not None else None)
        return AssistantTools(notebook, reminders, router, desk.grab_selection)
    return AssistantTools(notebook, reminders, router)


if __name__ == "__main__":
    # Ağ gerektirmeyen testler: nokta ayrıştırma ve doğrulamalı konumlandırma (sahte istemci)
    import base64
    import io

    from PIL import Image

    assert parse_point_reply('```json {"x": 120, "y": 80} ```', 400, 300) == (120.0, 80.0)
    assert parse_point_reply('{"x": 0.5, "y": 0.25}', 400, 300) == (200.0, 75.0)           # oran
    assert parse_point_reply('{"x": 900, "y": 500}', 400, 300) == (360.0, 150.0)            # 0-1000 ölçeği
    assert parse_point_reply('{"x": null, "y": null}', 400, 300) is None and parse_point_reply("yok", 400, 300) is None
    assert parse_point_reply('{"x": 5000, "y": 10}', 400, 300) is None                        # görüntü dışı
    img = Image.new("RGB", (600, 400), (240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    full = base64.b64encode(buf.getvalue()).decode()
    cb64, (cl, ct), (cw, ch) = crop_around(full, (580, 390))                                 # kenara yakın: kırpma taşmaz
    assert (cl, ct) == (600 - 260, 400 - 260) and (cw, ch) == (260, 260)

    class FakeVision:
        def __init__(self, replies): self.replies, self.n = list(replies), 0
        def chat_vision_once(self, messages, max_tokens=300):
            self.n += 1
            return self.replies.pop(0)

    # ilk tahmin doğrulanır: kırpma içindeki konumla incelir (kırpma sol-üst 340,140; 500/1000 -> +130)
    loc = make_locator(FakeVision(['{"x": 580, "y": 390}', '{"found": true, "x": 500, "y": 500}']))
    assert loc(full, "ikon", (600, 400)) == (340 + 130.0, 140 + 130.0)
    # ilk tahmin yanlış (doğrulama başarısız) -> normalize sorgusu denenir ve doğrulanır
    loc = make_locator(FakeVision(['{"x": 100, "y": 100}', '{"found": false}', '{"x": 800, "y": 600}', '{"found": true, "x": 500, "y": 500}']))
    got = loc(full, "ikon", (600, 400))
    assert got is not None and abs(got[0] - 480) < 150 and abs(got[1] - 240) < 150, got
    # hiçbiri doğrulanamazsa tıklanmaz
    loc = make_locator(FakeVision(['{"x": 100, "y": 100}', '{"found": false}', '{"x": 800, "y": 600}', '{"found": false}']))
    assert loc(full, "ikon", (600, 400)) is None
    print("factory testi geçti.")
