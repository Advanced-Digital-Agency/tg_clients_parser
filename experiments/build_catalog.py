"""Refresh the CSV portion of the bundled JSON, retaining reviewed entries and search settings."""
import csv
import json
from pathlib import Path


path = Path("src/tg_clients_parser/discovery.json")
config = json.loads(path.read_text(encoding="utf-8"))
entries = {item["url"]: item for item in config.pop("communities") if item.get("evidence") != "csv"}
with Path("telegram-communities-2026-12-14.csv").open(encoding="utf-8-sig", newline="") as file:
    for row in csv.DictReader(file, delimiter=";"):
        url = "https://t.me/" + row["Username"].lower()
        if url in entries:
            continue
        item = dict(url=url, country=None, evidence="csv", category=row["Категория"],
                    score=int(row["Релевантность"] or 0))
        for key, column in (("type", "Тип"), ("title", "Название"), ("topic", "Подкатегория"),
                            ("audience", "Аудитория"), ("members", "Участников")):
            if row[column]:
                item[key] = int(row[column]) if key == "members" else row[column]
        entries[url] = item

header = json.dumps(config, indent=2, ensure_ascii=False).removesuffix("\n}")
lines = ",\n".join("    " + json.dumps(item, ensure_ascii=False) for item in entries.values())
path.write_text(header + ',\n  "communities": [\n' + lines + "\n  ]\n}\n", encoding="utf-8")
