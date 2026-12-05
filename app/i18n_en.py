"""English messages for BOT_LANGUAGE=en. Keys are the Russian source strings used in `tr(...)` (see app/i18n.py).

tests/test_i18n.py checks that every key used in the code is here and that placeholders match.
"""

EN: dict[str, str] = {
    # --- backup, status, handlers
    "💾 Бэкап CalorieBot {name}": "💾 CalorieBot backup {name}",
    "⚠️ Бэкап не удался: {name}. Проверь логи.": "⚠️ Backup failed: {name}. Check the logs.",
    "• {x} — на 100 {x2}: {x3} · {x4}": "• {x} — per 100 {x2}: {x3} · {x4}",
    "\n(учтены только первые {MAX_PHOTOS_PER_BATCH} фото)": "\n(only the first {MAX_PHOTOS_PER_BATCH} photos were used)",
    "ещё не было": "none yet",
    "нет": "none",
    "⚙️ Работает {days} д {x} ч\nAI: {ai_model}, расход за месяц ${spent:.3f} из ${ai_monthly_budget_usd:.2f}\n"
    "Последний бэкап: {last_backup}\nПоследняя ошибка: {last_error}\nНеобработанных сообщений: {failed}":
        "⚙️ Up {days} d {x} h\nAI: {ai_model}, spent this month ${spent:.3f} of ${ai_monthly_budget_usd:.2f}\n"
        "Last backup: {last_backup}\nLast error: {last_error}\nUnprocessed messages: {failed}",
    "Понимаю текст, фото и голосовые.": "I understand text, photos and voice messages.",
    "Привет! Я считаю калории и БЖУ.\n\n": "Hi! I track calories and macros.\n\n",
    "База продуктов пока пуста.": "The product base is empty so far.",
    "Последние продукты:\n": "Recent products:\n",
    "Формат: /goals ккал [белки жиры углеводы], например /goals 2000 130 70 220":
        "Format: /goals kcal [protein fat carbs], e.g. /goals 2000 130 70 220",
    "Неизвестная команда. /help": "Unknown command. /help",
    "⚠️ Не смог открыть изображение (слишком большое или битое).": "⚠️ Could not open the image (too large or broken).",
    "⚠️ Внутренняя ошибка при обработке. Попробуй ещё раз.": "⚠️ Internal error while processing. Please try again.",
    "Голосовое длиннее {x} мин — запиши короче или по частям.":
        "Voice message is longer than {x} min — record a shorter one or split it.",
    "↩️ Отменить": "↩️ Undo",
    "Принимаю только фото и изображения.": "I accept only photos and images.",
    "Формат: /day 2026-11-27 или /day вчера": "Format: /day 2026-11-27 or /day yesterday",

    # --- render
    "{a}{x} ккал · Б {x2} Ж {x3} У {x4}": "{a}{x} kcal · P {x2} F {x3} C {x4}",
    "Сегодня": "Today",
    "🍳 {name} ({n_ingredients} ингр.)": "🍳 {name} ({n_ingredients} ingr.)",
    "{x}{x2} г": "{x}{x2} g",
    "✅ «{name}» готово\nИтоговый вес: {weight}{raw}\nВсего: {x}\nНа 100 г: {x2}":
        "✅ “{name}” is ready\nFinal weight: {weight}{raw}\nTotal: {x}\nPer 100 g: {x2}",
    "\n≈ {x} шт × {x2} г: стандартный вес, {size}. Точный вес — ответь на это сообщение, например «150 г».":
        "\n≈ {x} pcs × {x2} g: standard weight, {size}. For the exact weight reply to this message, e.g. “150 g”.",
    "{label}: {x} / {x2} ккал (осталось {x3})": "{label}: {x} / {x2} kcal ({x3} left)",
    "{label}: {x} ккал": "{label}: {x} kcal",
    "📊 Последние 7 дней": "📊 Last 7 days",
    "Сумма: {x}": "Sum: {x}",
    " (вес не измерен — оценка по сырым ингредиентам)": " (not weighed — estimated from raw ingredients)",
    "\nСырые ингредиенты: {x} г": "\nRaw ingredients: {x} g",
    "Изменить вес ингредиента — ответь на его сообщение «не 200, а 250 г».":
        "To change an ingredient's weight, reply to its message: “not 200, 250 g”.",
    "Б": "P",
    "Ж": "F",
    "У": "C",
    "Записей нет.": "No entries.",
    "• {name} {x} — {approx}{x2} ккал": "• {name} {x} — {approx}{x2} kcal",
    "Итого": "Total",
    "{x} ккал · Б {x2} Ж {x3} У {x4}": "{x} kcal · P {x2} F {x3} C {x4}",
    "Среднее (дни с записями): {x}": "Average (days with entries): {x}",
    "• {sign}{name} {x} — {approx}{x2} ккал": "• {sign}{name} {x} — {approx}{x2} kcal",
    "Ингредиентов пока нет.": "No ingredients yet.",
    "На 100 г: {x}": "Per 100 g: {x}",
    "(кнопками можно убрать первые 8 ингредиентов)": "(buttons can remove the first 8 ingredients)",
    " — размер не указан": " — size not stated",
    "Цель: {x} ккал": "Goal: {x} kcal",
    "Итоговый вес: {x}{x2} г": "Final weight: {x}{x2} g",
    "Осталось: {x} г": "Left: {x} g",
    " (не измерен)": " (not weighed)",
    "г": "g",
    "мл": "ml",
    "граммах": "grams",
    "готовится": "cooking",
    "готово": "ready",
    "этикетка": "label",
    "OFF": "OFF",
    "USDA": "USDA",
    "вручную": "manual",
    "≈ оценка": "≈ estimate",
    "Пн": "Mon",
    "Вт": "Tue",
    "Ср": "Wed",
    "Чт": "Thu",
    "Пт": "Fri",
    "Сб": "Sat",
    "Вс": "Sun",
    "мелкий (S)": "small (S)",
    "средний (M)": "medium (M)",
    "крупный (L)": "large (L)",
    "очень крупный (XL)": "extra large (XL)",

    # --- buttons and commands
    "Неделя": "Week",
    "Блюда": "Dishes",
    "↩️ Отменить последнее": "↩️ Undo last",
    "Блюда и остатки": "Dishes and leftovers",
    "Последние продукты": "Recent products",
    "Цели: /goals 2000 130 70 220": "Goals: /goals 2000 130 70 220",
    "Начало дня: /daystart 5": "Day start: /daystart 5",
    "Помощь": "Help",
    "✏️ Изменить": "✏️ Edit",
    "✏️ Изменить «{name}»": "✏️ Edit “{name}”",
    "🗑 Удалить": "🗑 Delete",
    "← Назад": "← Back",
    "📒 В мой дневник": "📒 To my diary",
    "➕ В «{name}»": "➕ To “{name}”",
    "≈ Примерно": "≈ Approximate",
    "Не знаю (≈ по ингредиентам)": "Don't know (≈ from ingredients)",
    "⚖️ Итоговый вес": "⚖️ Final weight",
    "✏️ Название": "✏️ Name",
    "🗑 Удалить блюдо": "🗑 Delete dish",
    "🔁 Приготовить снова": "🔁 Cook again",
    "Пиши как обычно, говори голосом или присылай фото:\n"
    "• голосом сразу списком: «курица 500 грамм, сметана 15% 100 грамм» → «✏️ Изменить» любую позицию\n"
    "• «съел банан 130 г», «2 крупных яйца», фото продукта на весах, фото этикетки\n"
    "• «начинаю готовить пасту» → ингредиенты → «готово, итоговый вес 1450»\n"
    "• пока другой готовит, на твой продукт бот спросит: в его блюдо или в твой дневник\n"
    "• «2 яйца по 67 г» — вес штуки; «2 крупных яйца» — стандартный вес (≈)\n"
    "• «съел 350 г пасты» — порция приготовленного блюда\n"
    "• исправления: ответь на сообщение бота «не 150, а 180» или «это была индейка»\n"
    "• /dishes — состав блюд, изменить вес или название, убрать ингредиент, удалить блюдо, "
    "«🔁 Приготовить снова» с тем же составом\n"
    "Команды: /today /week /day 2026-11-27 /dishes /products /goals 2000 130 70 220 /daystart 5":
        "Write as usual, speak or send photos:\n"
        "• voice, as a list: “chicken 500 grams, sour cream 15% 100 grams” → “✏️ Edit” any item\n"
        "• “ate a banana 130 g”, “2 large eggs”, a photo of food on a scale, a photo of a label\n"
        "• “starting to cook pasta” → ingredients → “done, total weight 1450”\n"
        "• while someone else is cooking, the bot asks where your food goes: their dish or your diary\n"
        "• “2 eggs 67 g each” — weight per piece; “2 large eggs” — standard weight (≈)\n"
        "• “ate 350 g of pasta” — a portion of a cooked dish\n"
        "• corrections: reply to the bot's message “not 150, 180” or “it was turkey”\n"
        "• /dishes — dish contents, change weight or name, remove an ingredient, delete a dish, "
        "“🔁 Cook again” with the same ingredients\n"
        "Commands: /today /week /day 2026-11-27 /dishes /products /goals 2000 130 70 220 /daystart 5",

    # --- router: voice, errors
    "🎤 Голосовые сейчас недоступны: у API-ключа нет доступа к модели расшифровки ({ai_transcribe_model}). Напиши текстом.":
        "🎤 Voice messages are unavailable: the API key has no access to the transcription model "
        "({ai_transcribe_model}). Please write instead.",
    "🎤 Не расслышал. Повтори, пожалуйста, или напиши текстом.": "🎤 Didn't catch that. Please repeat or write it.",
    "🎤 Расслышал: «{heard}»\n\n{text}": "🎤 Heard: “{heard}”\n\n{text}",
    "\n\nВсё верно?": "\n\nIs that right?",
    "Не могу отменить: {e}.": "Can't undo: {e}.",
    "⚠️ Не получилось выполнить действие. Попробуй сформулировать иначе.":
        "⚠️ Couldn't do that. Try phrasing it differently.",
    "⚠️ Не получилось распознать (ошибка AI-сервиса). Попробуй ещё раз чуть позже.":
        "⚠️ Recognition failed (AI service error). Try again a bit later.",
    "⚠️ Месячный лимит расходов на AI исчерпан. Ручные команды (/today, /week) работают.":
        "⚠️ The monthly AI budget is used up. Manual commands (/today, /week) still work.",
    "⚠️ Слишком много запросов подряд. Подожди несколько минут.": "⚠️ Too many requests in a row. Wait a few minutes.",

    # --- router: context for the model
    "Сейчас: {x}": "Now: {x}",
    "пока пусто": "empty so far",
    "Пользователь сейчас готовит «{name}». Состав: {comp}": "The user is cooking “{name}”. Ingredients: {comp}",
    "Активного блюда нет": "No active dish",
    "Другой пользователь готовит: ": "Another user is cooking: ",
    "Готовые блюда с остатком: ": "Finished dishes with leftovers: ",
    "Бот ждёт ответа на вопрос: {question}": "The bot is waiting for an answer to: {question}",
    "Пользователь исправляет одну запись: {desc}": "The user is editing one entry: {desc}",
    "Сообщение пользователя — расшифровка голосового: возможны ошибки распознавания":
        "The user message is a voice transcript: recognition errors are possible",
    "Сообщение — ответ на сообщение бота": "The message is a reply to a bot message",
    " о записи: {desc}": " about the entry: {desc}",
    "Последние записи: ": "Recent entries: ",
    "дневник": "diary",
    "блюдо": "dish",

    # --- router: logging food
    "Не понял, к чему это относится. Напиши полностью, например «съел банан 130 г».":
        "I couldn't tell what this refers to. Write it in full, e.g. “ate a banana 130 g”.",
    "Не понял. Напиши, например: «съел банан 130 г».": "I didn't get that. Write, for example: “ate a banana 130 g”.",
    "Без веса не посчитаю. Напиши вес в граммах — можно примерно, например «120 г».":
        "I can't count it without a weight. Write the weight in grams — an estimate is fine, e.g. “120 g”.",
    "Не понял ответ. Повтори, пожалуйста, полностью.": "I didn't understand the answer. Please repeat it in full.",
    "\nБлюдо уже удалено — не добавлено: ": "\nThe dish is already deleted — not added: ",
    "Не увидел, что добавить. Напиши, например: «банан 130 г».": "I don't see what to add. Write, for example: “banana 130 g”.",
    "\n(потом спрошу про: ": "\n(I'll ask about these next: ",
    "Какое блюдо? ": "Which dish? ",
    "⚠️ {name}: {reason}. Пришли фото этикетки ещё раз, чётче.":
        "⚠️ {name}: {reason}. Send a clearer photo of the label.",
    "Не нашёл КБЖУ для «{x}». Пришли фото этикетки или нажми «≈ примерно».":
        "No nutrition data found for “{x}”. Send a photo of the label or tap “≈ Approximate”.",
    "Сколько «{name}»? Напиши объём в мл (например, 330 мл).": "How much “{name}”? Write the volume in ml (e.g. 330 ml).",
    "Сколько «{name}»? Напиши вес (например, 150 г) или пришли фото весов.":
        "How much “{name}”? Write the weight (e.g. 150 g) or send a photo of the scale.",
    "«{name}» считается на 100 {x}. Сколько это в {x2}?": "“{name}” is counted per 100 {x}. How much is it in {x2}?",
    "Сколько весят {x} шт «{name}» вместе? Напиши вес в граммах — можно примерно.":
        "How much do {x} pcs of “{name}” weigh together? Write grams — an estimate is fine.",
    " (было {x} на 100)": " (was {x} per 100)",
    "\n↻ КБЖУ продукта в общей базе обновлено по этикетке{old}. Если это другой продукт — «Отменить».":
        "\n↻ The product's nutrition in the shared base was updated from the label{old}. "
        "If it's a different product, tap “Undo”.",
    "\n⚠️ Похоже на повтор — если это дубль, нажми «Отменить».": "\n⚠️ Looks like a repeat — if it's a duplicate, tap “Undo”.",
    "\n⚠️ Данные приблизительные или нестандартные — проверь по этикетке.":
        "\n⚠️ The data is approximate or unusual — check it against the label.",
    "\n↻ Блюдо уже было готово: пересчитано, обновлено порций: {recalculated}":
        "\n↻ The dish was already finished: recalculated, portions updated: {recalculated}",
    " (вчера)": " (yesterday)",
    "Сколько грамм «{name}»?": "How many grams of “{name}”?",
    "\nОсталось: {x} г": "\nLeft: {x} g",
    " ⚠️ съедено больше, чем весило блюдо": " ⚠️ more eaten than the dish weighed",

    # --- router: cooking
    "Сейчас готовится {x}. Добавить «{what}» в блюдо или записать тебе в дневник?":
        "{x} is being cooked now. Add “{what}” to the dish or log it to your diary?",
    "Сейчас ничего не готовится. Записать «{what}» тебе в дневник?": "Nothing is being cooked now. Log “{what}” to your diary?",
    "Это блюдо уже не готовится.": "That dish is no longer cooking.",
    "Это блюдо уже не готовится. Пришли продукт ещё раз.": "That dish is no longer cooking. Send the food again.",
    "👥 Присоединился к «{name}».": "👥 Joined “{name}”.",
    "Ты уже готовишь «{name}». Сначала заверши его («готово, вес …») или отмени («отмени»).":
        "You are already cooking “{name}”. Finish it first (“done, weight …”) or cancel it (“undo”).",
    "Что готовим? Напиши название, например «плов» (или «отмена»).":
        "What are we cooking? Write a name, e.g. “pilaf” (or “cancel”).",
    "Ок, ничего не начинаю.": "OK, not starting anything.",
    "👥 Присоединился к «{name}» — его уже начал другой пользователь.":
        "👥 Joined “{name}” — another user had already started it.",
    "🍳 Начали «{name}». Присылай ингредиенты — фото или текстом.": "🍳 Started “{name}”. Send the ingredients — photos or text.",
    "Сейчас никто не готовит. Начни своё: «начинаю готовить …».": "Nobody is cooking now. Start your own: “starting to cook …”.",
    "К какому блюду присоединиться?": "Which dish do you want to join?",
    "👥 Присоединился к «{name}» ({n} ингр.). Можешь добавлять ингредиенты.":
        "👥 Joined “{name}” ({n} ingr.). You can add ingredients.",
    "Нет активного блюда, которое можно завершить.": "There is no active dish to finish.",
    "Готовится несколько блюд — открой нужное в /dishes и укажи итоговый вес.":
        "Several dishes are cooking — open the right one in /dishes and set the final weight.",
    "Сколько весит готовое «{name}» (без кастрюли)? Напиши вес или пришли фото весов.":
        "How much does the finished “{name}” weigh (without the pot)? Write the weight or send a photo of the scale.",
    "«{name}» уже завершено.": "“{name}” is already finished.",
    "В блюде нет ни одного ингредиента — нечего завершать.": "The dish has no ingredients — nothing to finish.",
    "Не могу оценить вес: у части ингредиентов неизвестна масса. Взвесь готовое блюдо и напиши вес.":
        "Can't estimate the weight: some ingredients have no known mass. Weigh the finished dish and write the weight.",
    "Не понял, для какого блюда и какой вес. Пример: «итоговый вес пасты 1450» или открой блюдо в /dishes.":
        "I couldn't tell which dish and what weight. Example: “pasta total weight 1450”, or open the dish in /dishes.",
    "\n↻ Обновлено порций: {n}": "\n↻ Portions updated: {n}",
    "Блюд пока нет. Начни: «начинаю готовить …».": "No dishes yet. Start one: “starting to cook …”.",
    "🍳 {name} — готовится, {n} ингр.": "🍳 {name} — cooking, {n} ingr.",
    "🍲 {name}: осталось {x} г · на 100 г {x2}": "🍲 {name}: {x} g left · per 100 g {x2}",
    "\n\nНажми на блюдо, чтобы посмотреть состав, изменить или удалить.":
        "\n\nTap a dish to see its contents, edit or delete it.",
    "🍳 Начали «{name}» как в прошлый раз:\n": "🍳 Started “{name}” like last time:\n",
    "\n⚠️ Не скопировал: ": "\n⚠️ Not copied: ",
    " — пришли заново.": " — send them again.",
    "\nПроверь веса: «✏️ Изменить» → позиция. Что-то ещё — пришли как обычно. В конце — «готово, вес …».":
        "\nCheck the weights: “✏️ Edit” → item. Anything else — send as usual. At the end — “done, weight …”.",
    "Ок, название не меняю.": "OK, keeping the name.",
    "Это блюдо уже удалено.": "That dish is already deleted.",
    "Не понял, какое блюдо закончилось.": "I couldn't tell which dish is finished.",
    "Уточни название блюда: ": "Which dish exactly: ",
    "🗑 «{name}» убрано из списка остатков.": "🗑 “{name}” removed from leftovers.",
    "Блюдо": "Dish",

    # --- router: corrections, undo, edit menu
    "Не понял, что исправить. Ответь (reply) на сообщение бота с нужной записью; если в нём несколько продуктов — назови нужный.":
        "I couldn't tell what to correct. Reply to the bot's message with that entry; "
        "if it has several products, name the one you mean.",
    "Не нашёл КБЖУ для «{name}». Пришли фото этикетки.": "No nutrition data found for “{name}”. Send a photo of the label.",
    "Что именно исправить: вес или продукт?": "What should I correct: the weight or the product?",
    "У этого ингредиента нет продукта в базе — удали его и добавь заново.":
        "This ingredient has no product in the base — delete it and add it again.",
    "\n↻ Блюдо пересчитано, обновлено порций: {n_portions}": "\n↻ Dish recalculated, portions updated: {n_portions}",
    "Укажи новый вес в граммах (или мл).": "Give the new weight in grams (or ml).",
    "Не нашёл, что удалить. Ответь (reply) на сообщение бота с нужной записью; если в нём несколько продуктов — назови нужный.":
        "I couldn't find what to delete. Reply to the bot's message with that entry; "
        "if it has several products, name the one you mean.",
    "🗑 Удалено из дневника: {name} {x}": "🗑 Removed from the diary: {name} {x}",
    "🗑 Удалён ингредиент: {name} {x}": "🗑 Ingredient removed: {name} {x}",
    "\n↻ Блюдо пересчитано, обновлено порций: {n}": "\n↻ Dish recalculated, portions updated: {n}",
    "Здесь уже нечего изменять.": "There is nothing left to edit here.",
    "Эта запись уже удалена или отменена.": "That entry is already deleted or undone.",
    "Нечего отменять.": "Nothing to undo.",
    "↩️ Отменено.": "↩️ Undone.",
    "Уже отменено.": "Already undone.",
    "Этот вопрос уже неактуален.": "That question is no longer relevant.",
    "⚠️ {reason}. Пришли фото этикетки.": "⚠️ {reason}. Send a photo of the label.",
    "Как правильно вместо «{x}»? Напиши, скажи голосом или пришли фото: например «450 г», «индейка» или «индейка 450 г». «удали» — убрать запись.":
        "What should it be instead of “{x}”? Write, say it or send a photo: e.g. “450 g”, “turkey” or “turkey 450 g”. "
        "“delete” removes the entry.",
    "Этот ингредиент уже убран.": "That ingredient is already removed.",
    "✖ Убран «{name}».": "✖ Removed “{name}”.",
    " ↻ Пересчитано порций: {n}.": " ↻ Portions recalculated: {n}.",
    "Сколько весит готовое «{name}» (без посуды)? Напиши вес в граммах.":
        "How much does the finished “{name}” weigh (without the dish)? Write grams.",
    "Напиши новое название для «{name}» (или «отмена»).": "Write a new name for “{name}” (or “cancel”).",
    "Повторить можно только готовое блюдо.": "Only a finished dish can be cooked again.",
    "🗑 «{name}» удалено. Уже записанные порции в дневниках остались как были.":
        "🗑 “{name}” deleted. Portions already logged in diaries stay as they were.",

    # --- router: days and goals
    "Вчера": "Yesterday",
    "День": "Day",
    "Напиши цели, например: «цель 2000 ккал, белок 130, жиры 70, углеводы 220».":
        "Write your goals, e.g. “goal 2000 kcal, protein 130, fat 70, carbs 220”.",
    "Цели выглядят неправдоподобно.": "These goals look implausible.",
    "{x} ккал": "{x} kcal",
    "Б {x}": "P {x}",
    "Ж {x}": "F {x}",
    "У {x}": "C {x}",
    "🎯 Цели: ": "🎯 Goals: ",
    "Начало дня — час от 0 до 12, например /daystart 5.": "Day start is an hour from 0 to 12, e.g. /daystart 5.",
    "🕔 Новый день начинается в {hour:02d}:00. Еда до этого времени идёт в предыдущий день.":
        "🕔 A new day starts at {hour:02d}:00. Food before that counts for the previous day.",

    # --- services and lookup (reasons shown inside other messages)
    "нет данных о КБЖУ": "no nutrition data",
    "оценка не прошла проверку": "the estimate failed validation",
    "значения на этикетке не проходят проверку (": "the label values fail validation (",
    "по блюду уже записаны порции": "portions of this dish are already logged",
}
