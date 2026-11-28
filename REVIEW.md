1. В  odoo.conf є проперті list_db. Залишив  False. Для проду це небезпечно і випишу сюди.
2. Обмеження бази не створюються (_sql_constraints в Odoo 19)
Файл: models/hospital_timesheet.py:41-52, models/hospital_budget.py:43-49
Що не так: в Odoo 19 атрибут _sql_constraints ігнорується (у лозі "Model attribute '_sql_constraints' is no longer supported"). У базі немає unique(external_id), CHECK на hours і CHECK на дати бюджету.
Як відтворити: створити два таймшити з однаковим external_id, таймшит з hours = -5 або 100, бюджет з date_from > date_to - усе створюється. pg_constraint на hospital_timesheet показує тільки pkey і fkey.
Серйозність: висока - без unique повторні пачки турнікетів створюють дублікати.
Статус: виправлено - models.Constraint. На базі з уже наявними дублікатами обмеження не створиться (Odoo лише пише помилку в лог), потрібна міграція для очищення даних.