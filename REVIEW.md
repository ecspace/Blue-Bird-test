1. В  odoo.conf є проперті list_db. Залишив  False. Для проду це небезпечно і випишу сюди.
2. Обмеження бази не створюються (_sql_constraints в Odoo 19)
Файл: models/hospital_timesheet.py:41-52, models/hospital_budget.py:43-49
Що не так: в Odoo 19 атрибут _sql_constraints ігнорується (у лозі "Model attribute '_sql_constraints' is no longer supported"). У базі немає unique(external_id), CHECK на hours і CHECK на дати бюджету.
Як відтворити: створити два таймшити з однаковим external_id, таймшит з hours = -5 або 100, бюджет з date_from > date_to - усе створюється. pg_constraint на hospital_timesheet показує тільки pkey і fkey.
Серйозність: висока - без unique повторні пачки турнікетів створюють дублікати.
Статус: виправлено - models.Constraint. На базі з уже наявними дублікатами обмеження не створиться (Odoo лише пише помилку в лог), потрібна міграція для очищення даних.
Примітка: SQL-обмеження всередині сервера кидає psycopg2.IntegrityError, а не UserError; Odoo перетворює його на ValidationError лише на межі RPC-запиту (odoo/service/model.py). @api.constrains не допомагає: у create INSERT виконується до перевірок. Тому додано явну перевірку значень у create/write (ValidationError), SQL-обмеження лишились як останній захист.
Перевірка: в odoo shell create з hours=-5 і бюджет з date_from > date_to тепер дають odoo.exceptions.ValidationError замість psycopg2 CheckViolation.
3. Перекриття бюджетів перевіряється лише на Python
Файл: models/hospital_budget.py, _check_overlap
Що не так: два одночасні create бюджетів одного відділення з періодами, що перекриваються, обидва пройдуть перевірку - кожна транзакція не бачить іншої.
Як відтворити: потрібні дві паралельні транзакції; на практиці бюджети створюють рідко і вручну.
Серйозність: низька.
Статус: не виправлено. Повне рішення - EXCLUDE-обмеження з daterange (потрібне розширення btree_gist); не варте складності для операції, яку робить одна людина раз на період.