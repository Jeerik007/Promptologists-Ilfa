# Сертификат для GigaChat

`russian_trusted_root_ca_pem.crt` — публичный корневой сертификат Russian Trusted Root CA.

- Источник: https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt
- Инструкция провайдера: https://developers.sber.ru/docs/ru/gigachat/certificates
- Получен 29 ноября 2026 года по HTTPS с проверкой TLS.
- SHA-256 сертификата в DER: `d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31`.
- Срок действия до 27 февраля 2032 года.

При отсутствии явно заданного `ca_bundle` или `GIGACHAT_CA_BUNDLE_FILE` приложение добавляет этот сертификат к стандартным доверенным корням только для своих запросов. Системное хранилище и окружение Python не изменяются, проверка имени сервера и TLS остаётся включённой. Заданный пользователем PEM-файл имеет приоритет.
