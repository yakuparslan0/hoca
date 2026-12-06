"""Eylem kaydı: her bilgisayar işlemi adı, açıklaması, JSON şema parametreleri, risk kuralı ve işleyicisiyle
tek yerde tanımlanır. Groq'a giden "tools" listesi buradan üretilir; model yalnızca kayıtlı eylemleri çağırabilir.

Yeni bir eylem eklemek: ActionSpec oluşturup `registry.register(...)` çağırmak yeterli (bkz. actions/desktop.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from utils.logger import get_logger

log = get_logger("actions")


@dataclass
class ActionSpec:
    name: str
    description: str
    handler: Callable[..., str]                      # Türkçe kısa sonuç cümlesi döndürür
    params: Dict[str, dict] = field(default_factory=dict)
    required: List[str] = field(default_factory=list)
    # Onay gerektiriyorsa sorulacak soruyu, gerektirmiyorsa None döndürür
    risk: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None

    def tool(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {"type": "object", "properties": self.params, "required": self.required},
            },
        }


class ActionError(Exception):
    """Kullanıcıya okunabilecek Türkçe hata (ör. 'Spotify'ı bulamadım')."""


class ActionRegistry:
    def __init__(self) -> None:
        self._specs: Dict[str, ActionSpec] = {}

    def register(self, spec: ActionSpec) -> None:
        self._specs[spec.name] = spec

    def names(self) -> List[str]:
        return list(self._specs)

    def get(self, name: str) -> Optional[ActionSpec]:
        return self._specs.get(name)

    def tools(self) -> List[dict]:
        return [s.tool() for s in self._specs.values()]

    def clean_args(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Şemada olmayan argümanları atar, eksik zorunlu argüman varsa ActionError verir."""
        spec = self._specs.get(name)
        if spec is None:
            raise ActionError(f"'{name}' diye bir işlem bilmiyorum.")
        clean = {k: v for k, v in (args or {}).items() if k in spec.params and v is not None and v != ""}
        missing = [r for r in spec.required if r not in clean]
        if missing:
            raise ActionError("Bu işlem için biraz daha bilgi lazım.")
        return clean

    def risk_question(self, name: str, args: Dict[str, Any]) -> Optional[str]:
        spec = self._specs.get(name)
        if spec is None or spec.risk is None:
            return None
        try:
            return spec.risk(args)
        except Exception:
            return "Bunu yapmamı onaylıyor musun?"

    def run_ex(self, name: str, args: Dict[str, Any]) -> tuple:
        """(başarılı_mı, Türkçe sonuç cümlesi)"""
        spec = self._specs.get(name)
        if spec is None:
            return False, f"'{name}' diye bir işlem bilmiyorum."
        log.info("Eylem: %s %s", name, {k: (str(v)[:60]) for k, v in args.items()})
        try:
            return True, spec.handler(**args)
        except ActionError as exc:
            log.info("Eylem '%s' yapılamadı: %s", name, exc)
            return False, str(exc)
        except Exception as exc:
            log.warning("Eylem '%s' başarısız: %s", name, exc)
            return False, "Bunu yaparken bir sorun çıktı."

    def run(self, name: str, args: Dict[str, Any]) -> str:
        return self.run_ex(name, args)[1]
