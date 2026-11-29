"""Safe GigaChat connection check: no patient data, prompts or secret output."""
import argparse
import json
from pathlib import Path
import tomllib

from ilfa.generation import GigaChatClient, GenerationError


def main():
    parser=argparse.ArgumentParser(description="Check GigaChat authorization and model availability")
    parser.add_argument("--config",type=Path,default=Path(__file__).resolve().parents[1]/".streamlit"/"secrets.toml")
    args=parser.parse_args()
    try:
        options={}
        if args.config.exists():
            document=tomllib.loads(args.config.read_text(encoding="utf-8-sig"))
            section=document.get("gigachat",{})
            if not isinstance(section,dict):
                raise GenerationError("В secrets.toml нужен раздел [gigachat]")
            for field in ("credentials","access_token","scope","model","base_url","auth_url","ca_bundle"):
                if section.get(field): options[field]=section[field]
        result=GigaChatClient(**options).check_connection()
        print(json.dumps(result,ensure_ascii=True))
        return 0 if result["model_available"] else 2
    except (GenerationError,OSError,ValueError,TypeError):
        # Avoid printing exception bodies from config parsing: they may contain secrets.
        import sys
        exc=sys.exception()
        message=str(exc) if isinstance(exc,GenerationError) else "Не удалось прочитать настройки. Проверьте secrets.toml"
        print(json.dumps({"connected":False,"error":message},ensure_ascii=True))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
