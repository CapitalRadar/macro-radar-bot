# CapitalRadar — наблюдение, не торговый сигнал
27.12.2026. Исследовательский изолированный модуль, не развёрнут.
19 пар Binance Spot (15 существующих + ARB/ZRO/OP/FIL, без HBAR). Отбор: exchangeInfo активный TRADING SPOT, rolling 24h оборот >= 2m USDT и спред <=0,20%. Новые пары при отказе остаются в watch-списке, с явной причиной отказа; котировки Binance могут отличаться от Bybit.
TF: 15m/1H/4H/6H/12H/24H/2D/3D/1W. 6H/12H из закрытых 1H, 2D/3D из закрытых суток UTC, границы кратны Unix epoch (могут отличаться на другом графике); 1W нативный UTC, понедельник; при тайм-ауте нативного API — только из уже проверенных 24H, полные недели с понедельника, не менее 24; происхождение отмечено в отчёте. Проверяем непрерывность и последнюю закрытую свечу. Неполные данные маркируем. Контекст BTC/ETH проверяется по EMA20/50 и наклону на 1H/4H; если контекст неполон — без кандидатов; если оба лидера нисходящие на обоих TF — без рассмотрения покупок. До 3 наблюдений разных монет, желательно 3 разных горизонта; зона — подтверждённый swing high/low, касание — последняя закрытая 15m свеча. Условное подтверждение/отмена — исследовательское наблюдение, не вход/прибыль. Это НЕ UBC, USB, U-breaker. Длинные тени/rejection-block пока не внедрены.
Отдельный state /var/lib/capitalradar-watch/watch.sqlite3, архив отчётов. Ключ UTC slot+mode. SENDING записан до отправки, SENT только с положительным telegram_message_id; UNKNOWN/SENDING/REJECTED не повторяются, сухой и live разделены. Таймер every 2h, нечётные часы в :09 Челябинск; ожидание общего lock до :15, жёсткий дедлайн :20 перед paper 21:20 и scan :22. Общий ресурсный lock существующего сканера (не создавать, не перезаписывать его). Бюджет публичных данных 120с, SIGALRM до :20 и системный timeout максимум 11мин от запуска. При занятости пропускает наблюдение, не сдвигает старый scan. Не меняет основной repo, макро/paper/scan и их состояние. Проверка на реальном H10 ещё необходима.
Офлайн: 23 проверки, python3 -B -m unittest -v test_watch
Свежий preview (без отправки): python3 -B watchlist.py --preview --diagnostic
Реальный cloud-preview 27.12 15:00: 43.88с, BTC/ETH 1H/4H вверх, 15/19 ликвидны, 7/19 все TF. ZRO $1.16m/24h/spread .162%; OP $.59m/.157%; FIL $1.14m/.023% — остаются watch, не кандидаты. Примеры AVAX 1H сопротивление 5.771223–5.782777 при 5.777, XRP 4H поддержка 0.80386107–0.80733893 при .8056, BNB 24H сопротивление 466.01996429–471.58003571 при 469.4. Это исторический срез, а не цена сейчас.
Диагностический preview в 15:15 Челябинск: 46.84с, 15/19 ликвидны, 7 полных, все 8 не-недельных ТФ доступны у 15/15; 7 таймаутов нативных 1W, HYPE — недостаточная недельная история. В этом пакете тайм-аут 1W исправлен безопасной агрегацией проверенного 24H.
Документация рынка: https://developers.binance.com/en/docs/products/spot/rest-api/market-data-endpoints

## Безопасная установка на существующий сервер
Пакет watch-stage.sh самодостаточен. Загружается по неизменяемому commit SHA, SHA-256 сверяется до запуска. Не использовать curl | bash. bash watch-stage.sh --self-test — офлайн-тесты, без изменений системы и без root; bash watch-stage.sh --install — только после разрешения, под root. Откажется от перезаписи существующей watch-установки и потребует существующего пользователя capitalradar, venv и lock. Устанавливает root-owned отдельный каталог /opt/capitalradar/watch и 2 dry-run unit-файла, не reload/start/enable, не читает секреты. Существующий pinned checkout не затрагивается.
После согласованной установки:
  systemctl daemon-reload
  systemctl enable --now capitalradar-watch.timer
  systemctl list-timers 'capitalradar-*' --all --no-pager
Дождаться :09 (нечётные часы Челябинск). Проверить journalctl -u capitalradar-watch.service -n 10 --no-pager, статус DRY_RUN и новый архив, потом success старой scan службы в :22 и :37. Не считать свежую котировку доказательством работы всех 9 TF, проверять coverage и отсутствие SKIPPED_BUSY; если данных мало, сначала диагностировать.
Live только отдельным новым drop-in после согласованного dry-run. Взять точные существующие пути LoadCredential=bot_token:... и LoadCredential=chat_id:... из метаданных macro unit, не читать содержимое файлов, не создавать нового токена или адресата. Пример /etc/systemd/system/capitalradar-watch.service.d/live.conf:
  [Service]
  UnsetEnvironment=
  UnsetEnvironment=BOT_TOKEN CHAT_ID TELEGRAM_TOKEN
  LoadCredential=bot_token:<точный исходный путь существующего бота>
  LoadCredential=chat_id:<точный исходный путь существующего бота>
  Environment=CAPITALRADAR_WATCH_DELIVERY_ENABLED=YES
  Environment=CAPITALRADAR_WATCH_CUTOVER_UTC=<текущее UTC время ISO-8601>
  ExecStart=
  ExecStart=/opt/capitalradar/venv/bin/python -B /opt/capitalradar/watch/watch_runner.py --deliver
После проверки drop-in reload manager, не запускай службу вручную. Ждать первый будущий нечётный :09 после cutover. Проверка ledger — SELECT slot_utc,mode,status,telegram_message_id FROM watch_jobs ORDER BY slot_utc DESC LIMIT 3 (открыть SQLite read only). SENT только с +message_id; при UNKNOWN/SENDING/REJECTED не пересылай. Подтверждение получателя отдельно.
Rollback: disable --now только capitalradar-watch.timer; проверить, не выполняется ли служба, дать завершиться в пределах таймаута; убрать только новый live drop-in, daemon-reload. Старые unit/repo/state/credentials и watch ledger не удалять. Не включать GitHub отправку.

Повторный live-preview после weekly fallback: 27.12 15:15 Челябинск, 53,72 с, 15/19 ликвидны, 14/15 ликвидных пар имеют полный комплект 9 ТФ; HYPE — недостаточная недельная история. 23/23 офлайн-проверок. SHA256 установщика: 7fd927d9133be8e1210090944a3254086fa7068a7b17cb27a84bc312631b1c0d. Пин: 143190ef76544504159f1017847623911dd7706a.
