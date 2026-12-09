# Spec Delta

## REMOVED Requirements

### Requirement: Parallel tasks use correlated internal chats

**Reason**: Одиночный маршрут выполняется в исходном чате.

**Migration**: Для новых ответов отслеживать сообщение агента в основном чате.

### Requirement: Internal execution does not clutter normal history

**Reason**: Одиночный маршрут выполняется в исходном чате.

**Migration**: Существующие внутренние чаты сохраняют штатные признаки видимости OWUI.

### Requirement: Parent chat shows progress for each task

**Reason**: Одиночный маршрут выполняется в исходном чате.

**Migration**: Показывать статус передачи и ошибки текущего исполнителя в основном чате.

### Requirement: Execution links remain available after reload

**Reason**: Одиночный маршрут выполняется в исходном чате.

**Migration**: Старые ссылки продолжают подчиняться штатной доступности сохранённых чатов.

### Requirement: Execution history opens in the ordinary chat interface

**Reason**: Одиночный маршрут выполняется в исходном чате.

**Migration**: Историю нового исполнения открывать в исходной ветке основного чата.

### Requirement: Inspection preserves native access checks

**Reason**: Одиночный маршрут выполняется в исходном чате.

**Migration**: Для старых ссылок и файлов продолжает действовать проверка доступа OWUI.

### Requirement: Parent and child lifecycle remain native

**Reason**: Одиночный маршрут выполняется в исходном чате.

**Migration**: Обновление Lite не удаляет чаты. Существующими записями управляет OWUI.
