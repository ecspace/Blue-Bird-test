# DEPLOY

1. Збірка образу

Що було: docker compose build падав на pip install з помилкою externally-managed-environment.
Як знайшов: вивід docker compose build.
Що змінив: Dockerfile - USER root і --break-system-packages для pip install, потім знову USER odoo.

2. Шлях до аддонів

Що було: Odoo не бачив модуль hospital_budget.
Як знайшов: в odoo.conf шлях /mnt/extra_addons, а в docker-compose.yml том змонтовано в /mnt/extra-addons.
Що змінив: виправив addons_path в odoo.conf.

3. Websocket і старт бази

Що було: оновлення в реальному часі не доходили до браузера; Odoo міг стартувати раніше, ніж Postgres був готовий.
Як знайшов: при workers = 2 websocket обслуговується на порту 8072, а nginx проксіював /websocket на 8069; depends_on не чекав готовності бази.
Що змінив: nginx.conf - /websocket іде на upstream odoo_websocket; docker-compose.yml - healthcheck для db і condition: service_healthy.

4. База з модулем

Що було: після старту з нуля відкривався менеджер баз, бази hospital не було.
Як знайшов: docker compose down -v і up -d; у README установка модуля - окремий ручний крок.
Що змінив: сервіс odoo-init у docker-compose.yml встановлює модуль у базу hospital, odoo стартує після нього; в odoo.conf db_name - Odoo показує лише цю базу.

5. Попередження про http_interface

Що було: при кожному старті Odoo попереджав, що в Odoo 20 http_interface за замовчуванням стане 127.0.0.1.
Як знайшов: лог старту.
Що змінив: odoo.conf - http_interface = 0.0.0.0, щоб nginx і надалі досягав Odoo по мережі compose.

Примітка: odoo-init не оновлює вже встановлений модуль. Після змін у коді:
  docker compose run --rm --no-deps odoo odoo -u hospital_budget --stop-after-init
  docker compose restart odoo

Перевірка:
  docker compose down -v
  docker compose up -d --build
  http://localhost:8080, логін admin / admin
