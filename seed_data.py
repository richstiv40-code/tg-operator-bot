import db


def make_week(default_shift: str, off_day: int | None = None, overrides: dict[int, str] | None = None) -> dict[str, str]:
    sched = {str(d): default_shift for d in range(7)}
    if off_day is not None:
        sched[str(off_day)] = "off"
    if overrides:
        for d, v in overrides.items():
            sched[str(d)] = v
    return sched


OPERATORS = [
    # 10-20 qatorlar (ish vaqti + dam kuni + uborka kuni)
    ("Адиба Боймуродова", make_week("18:00-02:00", off_day=5), 5),
    ("Мохинур Муродуллаева", make_week("17:00-01:00", off_day=6), 5),
    ("Абдужалил Азимжонов", make_week("17:00-01:00", off_day=2), 0),
    ("Асадбек Курбанов", make_week("20:00-04:00", off_day=4), 2),
    ("Азиз Арипов", make_week("19:00-03:00", off_day=None), 0),
    ("Асадулло Убайдуллаев", make_week("19:00-03:00", off_day=0), 3),
    (
        "Бахтийор Исломов",
        make_week("17:00-01:00", off_day=5, overrides={3: "11:00-01:00", 4: "21:00-05:00", 6: "21:00-05:00"}),
        1,
    ),
    ("Ахмеджан Нуриллаев", make_week("20:00-04:00", off_day=2), 1),
    ("Азамхужа Раматхужаев", make_week("20:00-04:00", off_day=5), 2),
    ("Умида Йулдашева", make_week("17:00-01:00", off_day=6, overrides={5: "21:00-05:00"}), 4),
    ("Абдулахатов Мустафа", make_week("17:00-01:00", off_day=4), None),
    # Uborka jadvalidan qolgan operatorlar (ish vaqti hali kiritilmagan)
    ("Вахоб Дустов", {}, 6),
    ("Диас Абдакимов", {}, 4),
    ("Жасур Темиров", {}, 6),
    ("Нодир Кочкоров", {}, 3),
    ("Алмат Ермагамбетов", {}, None),
    ("Амиров Сайфулложон", {}, 5),
]


def main() -> None:
    db.init_db()
    for name, sched, cleaning_day in OPERATORS:
        db.upsert_operator(full_name=name, schedule=sched, cleaning_day=cleaning_day)
    print(f"Jami {len(OPERATORS)} ta operator bazaga kiritildi!")


if __name__ == "__main__":
    main()
