<div align="center">

<img src="docs/banner-winter.png" alt="FlowZap — Discord, YouTube, Telegram и нейросети одной кнопкой" width="100%">

<br>

[![Скачать](https://img.shields.io/github/v/release/xxFireflyxx/FlowZap-Zapret-GUI?label=%D1%81%D0%BA%D0%B0%D1%87%D0%B0%D1%82%D1%8C&style=for-the-badge&color=22e4ff&labelColor=0d0f1c)](https://github.com/xxFireflyxx/FlowZap-Zapret-GUI/releases/latest)
[![Загрузки](https://img.shields.io/github/downloads/xxFireflyxx/FlowZap-Zapret-GUI/total?label=%D0%B7%D0%B0%D0%B3%D1%80%D1%83%D0%B7%D0%BA%D0%B8&style=for-the-badge&color=7c5cff&labelColor=0d0f1c)](https://github.com/xxFireflyxx/FlowZap-Zapret-GUI/releases)
[![Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011-20e39c?style=for-the-badge&labelColor=0d0f1c)](#-установка)
[![Kaspersky: угроз не обнаружено](https://img.shields.io/badge/Kaspersky-%D1%83%D0%B3%D1%80%D0%BE%D0%B7%20%D0%BD%D0%B5%D1%82-3cffa0?style=for-the-badge&labelColor=0d0f1c)](https://opentip.kaspersky.com/2CF974F2602A7C60FE3E4FF1708BC4557F05416ACFE9001C19E7D5A5CAD562FB/?tab=upload)

**Русский** · [English](#english)

</div>

FlowZap — приложение для Windows, которое возвращает Discord и YouTube, подключает Telegram через прокси и открывает нейросети — ChatGPT, Gemini и другие сервисы, которые сами закрыли доступ из России. Внутри — проверенный обход [Flowseal/zapret-discord-youtube](https://github.com/Flowseal/zapret-discord-youtube) и [Flowseal/tg-ws-proxy](https://github.com/Flowseal/tg-ws-proxy), а снаружи — три плитки и пара кликов. Ни консоли, ни `.bat`-файлов, ни ручной настройки.

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/winter/home-dark.png">
  <img src="docs/winter/home-light.png" alt="Главный экран FlowZap: обход, DNS и Telegram Proxy включены" width="100%">
</picture>

</div>

> [!NOTE]
> FlowZap активно развивается. Что-то не работает — [напишите в Issues](../../issues/new), это очень помогает.

<img src="docs/winter/divider.svg" alt="" width="100%">

## ✨ Что умеет

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/features-dark.png">
  <img src="docs/features-light.png" alt="Обход блокировок, свой DNS, Telegram Proxy, проверка пресетов, работа без прав администратора, автозагрузка, обновления, Game Filter, шесть тем" width="100%">
</picture>

<details>
<summary>Подробнее о возможностях</summary>

<br>

- 🔍 **Проверка пресетов** — FlowZap по очереди пробует каждый пресет и показывает, что с ним работает: Discord, YouTube, Google и Cloudflare — отдельными цветными метками (🟢 работает · 🟡 частично · 🔴 нет). Лучший — сверху: с ним полностью работают Discord и YouTube, а при равенстве он самый быстрый.
- ✍️ **Подписанные обновления** — каждое обновление FlowZap подписано автором; поддельное или повреждённое FlowZap не установит.
- 📢 **Объявления от автора** — если нужно сообщить что-то важное (например, обновиться вручную), на главной появится плашка. Без рекламы; закрыли крестиком — больше не покажется.
- 🔐 **Без прав администратора** — один раз ставится фоновая служба FlowZap Service (одно окно Windows), дальше FlowZap запускается как обычная программа.
- ⬇️ **Всё скачивается само** — при первом нажатии «Включить» FlowZap загрузит zapret и проверит файлы по контрольной сумме.
- 🔄 **Обновления в один клик** — FlowZap, zapret и TG Proxy обновляются на вкладке «Обновления». Если загрузка с GitHub упёрлась в лимит из-за DNS, FlowZap сам повторит её без него.
- 💾 **Помнит, что было включено** — после перезагрузки Windows обход, DNS и прокси вернутся как были.
- 🎮 **Game Filter** — обход для онлайн-игр: TCP, UDP или оба.
- 📱 **Прокси для телефона** — телефон в той же Wi-Fi сети может пользоваться прокси компьютера, подключается по QR-коду.
- 🎨 **Шесть тем** — Светлая, Земляная, Персиковая, Тёмная, Карбон и Неон, у каждой своё «северное сияние» на фоне.
- 🚀 **Автозапуск с Windows** и сворачивание в трей.
- 🎄 **Новогоднее настроение** — с 24 декабря по 14 января FlowZap преображается. А если задержаться на главной вкладке, можно заметить кое-что интересное…

</details>

<br>
<img src="docs/winter/divider.svg" alt="" width="100%">

## 📥 Установка

1. Скачайте архив `flowzap-vX.X.X.zip` со страницы **[Releases](https://github.com/xxFireflyxx/FlowZap-Zapret-GUI/releases/latest)**.
2. Распакуйте его в любую папку, например `C:\FlowZap` — не на рабочий стол внутри архива.
3. Запустите **`FlowZap.exe`**. Права администратора не нужны.

> [!TIP]
> Windows SmartScreen может показать «Windows защитила ваш компьютер» — у FlowZap пока нет платной цифровой подписи. Нажмите **Подробнее → Выполнить в любом случае**. При первом запуске это окно может появиться **дважды**: для самого FlowZap и для фоновой службы. Перед этим Защитник Windows может на несколько секунд проверить файл в облаке — это нормально.

**Требования:** Windows 10 (версия 1809 или новее) или Windows 11, 64-битная система. Для первой загрузки zapret нужен интернет.

Рекомендуем иметь 1 ГБ свободной оперативной памяти и 200 МБ свободного места на диске для установки и обновлений.

<img src="docs/winter/divider.svg" alt="" width="100%">

## 🚀 Первый запуск

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/steps-dark.png">
  <img src="docs/steps-light.png" alt="Четыре шага: включите обход, разрешите службу, дождитесь проверки пресетов, нажмите «Использовать»" width="100%">
</picture>

1. **Нажмите тумблер «Обход блокировок»** на главной — FlowZap скачает zapret.
2. Затем он **сам проверит пресеты и подскажет лучший** — около полутора минут, ход видно по полосе в блоке «Пресеты». В начале Windows один раз спросит разрешение на установку **фоновой службы** (окно UAC) — согласитесь. Больше это окно появляться не будет.
3. Когда проверка закончится, у лучшего пресета нажмите **«Использовать»** и включите тумблер ещё раз. Цветные метки рядом с пресетом показывают, что с ним открывается: Discord, YouTube, Google, Cloudflare.
4. Готово — Discord и YouTube открываются. В следующий раз хватит одного тумблера, а можно и вовсе включить обход при запуске в **Настройках**.

<div align="center">
<img src="docs/screenshots/check.webp" alt="Проверка пресетов: FlowZap по очереди пробует каждый" width="90%">
<br><sub>Проверка пресетов (ускорено — на деле около 1,5 мин)</sub>
</div>

### Свой DNS и нейросети
На главной вкладке нажмите на название сервера в блоке **«Свой DNS»**, выберите сервер и включите тумблер. От выбранного сервера зависит, какие сервисы откроются, в том числе ChatGPT и Gemini. В разделе **Параметры → DNS-серверы** можно сравнить время ответа серверов и добавить свой.

Когда вы отключаете «Свой DNS» или выходите из FlowZap, программа восстанавливает прежние настройки DNS, включая адреса, которые вы указали вручную.

### Telegram Proxy
1. Включите тумблер **«Telegram Proxy»** на главной.
2. Нажмите **«Подключить в Telegram»** — Telegram откроется и предложит добавить прокси. Нажмите «Подключить».
3. На плитке появится зелёная точка — Telegram работает через прокси.

Порт, секрет и дополнительные настройки — во вкладке **Параметры → Telegram Proxy**.

#### Прокси для телефона
Телефон в той же Wi-Fi сети может пользоваться прокси компьютера:

1. Включите Telegram Proxy на главной.
2. **Параметры → Telegram Proxy** → включите **«Прокси для телефона»**. Если Windows спросит про брандмауэр — разрешите доступ для **частных сетей**.
3. Нажмите **«QR-код»** и наведите на него камеру телефона — Telegram предложит подключить прокси, нажмите «Подключить».

Без камеры: **«Скопировать ссылку»**, отправьте её себе на телефон (например, в «Избранное» в Telegram) и откройте там.

Прокси работает, пока компьютер включён и FlowZap запущен.


<img src="docs/winter/divider.svg" alt="" width="100%">

## 🖼️ Интерфейс

<div align="center">
<img src="docs/screenshots/themes.webp" alt="Шесть тем FlowZap: Светлая, Тёмная, Земляная, Карбон, Персиковая, Неон" width="90%">
<br><sub>Шесть тем: Светлая, Тёмная, Земляная, Карбон, Персиковая и Неон</sub>
</div>

<table>
<tr>
<td align="center"><b>Параметры</b></td>
<td align="center"><b>Обновления</b></td>
</tr>
<tr>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/parameters-dark.png">
  <img src="docs/screenshots/parameters-light.png" alt="Параметры: разделы DNS, Сайты и Telegram Proxy — открыт список сайтов для обхода" width="100%">
</picture>

</td>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/updates-dark.png">
  <img src="docs/screenshots/updates-light.png" alt="Обновления: FlowZap, zapret и TG Proxy" width="100%">
</picture>

</td>
</tr>
<tr>
<td align="center"><b>Настройки</b></td>
<td align="center"><b>Главная</b></td>
</tr>
<tr>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/settings-dark.png">
  <img src="docs/screenshots/settings-light.png" alt="Настройки: запуск, темы, фоновая служба" width="100%">
</picture>

</td>
<td width="50%">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/home-dark.png">
  <img src="docs/screenshots/home-light.png" alt="Главная" width="100%">
</picture>

</td>
</tr>
</table>

| Вкладка | Что там |
|---|---|
| **Главная** | Три плитки — обход, DNS, Telegram Proxy — и блок «Пресеты» с лучшим пресетом и проверкой |
| **Параметры** | DNS-серверы, списки сайтов для обхода, настройки Telegram Proxy |
| **Обновления** | FlowZap, zapret и TG Proxy: версия, что нового, обновить |
| **Настройки** | Тема, автозапуск, трей, фоновая служба, ярлык, логи |

---

## 🛡️ Проверка безопасности

Kaspersky не обнаружил угроз в проверенном `FlowZap.exe` версии **1.2.2**. [VirusTotal](https://www.virustotal.com/gui/file/2cf974f2602a7c60fe3e4ff1708bc4557f05416acfe9001c19e7d5a5cad562fb?nocache=1) [Отчёт Kaspersky OpenTIP](https://opentip.kaspersky.com/2CF974F2602A7C60FE3E4FF1708BC4557F05416ACFE9001C19E7D5A5CAD562FB/?tab=upload)

О возможных ложных срабатываниях и драйвере WinDivert — [в FAQ](#antivirus).

Обновления FlowZap и объявления автора подписаны цифровой подписью: приложение проверяет её и отклоняет подменённые или повреждённые файлы.

<img src="docs/winter/divider.svg" alt="" width="100%">

## ❓ Частые вопросы

<details>
<summary><b>Discord или YouTube всё равно не открываются</b></summary>

<br>

Нажмите **«Проверить заново»** в блоке «Пресеты» — провайдеры меняют блокировки, и лучший пресет со временем может смениться. Цветные метки у пресетов подскажут, что именно не открывается. Если ни один не работает — обновите zapret во вкладке «Обновления»: Flowseal регулярно выпускает новые пресеты.

</details>

<details>
<summary><b>Telegram не подключается через прокси, на плитке «Старый секрет»</b></summary>

<br>

Telegram пытается подключиться к прокси со старым паролем (секретом) — так бывает, если секрет или порт сменили в **Параметрах → Telegram Proxy**. Нажмите **«Подключить в Telegram»** на плитке и подтвердите в Telegram. Если вы меняли секрет при открытом Telegram, FlowZap сам откроет окно подтверждения. Телефон, подключённый раньше, нужно подключить заново по QR-коду.

</details>

<details>
<summary><b>Как открываются ChatGPT, Gemini и другие нейросети?</b></summary>

<br>

Некоторые встроенные DNS-серверы направляют запросы к поддерживаемым сайтам через свои серверы. Для проверки включите **«Свой DNS»** на главной вкладке. Запускать zapret для этого не нужно. Если сайт не открылся, нажмите на название DNS-сервера и выберите другой.

</details>

<details>
<summary><b>Почему при запуске Windows «Свой DNS» ждёт подключения к сети?</b></summary>

<br>

Иногда FlowZap запускается раньше, чем Windows успевает подключиться к сети. Если «Свой DNS» был включён, FlowZap показывает «Ожидание подключения к сети» и повторяет попытку каждые 5 секунд в течение минуты. Если сеть появилась позже, включите «Свой DNS» вручную на главной вкладке.

</details>

<details>
<summary><b>Зачем фоновая служба и безопасно ли это?</b></summary>

<br>

Обход (WinDivert) и смена DNS требуют прав администратора. Чтобы не запускать FlowZap от администратора каждый раз, их выполняет маленькая служба **FlowZap Service**. Она умеет только это: запустить или остановить обход, поменять или сбросить DNS, обновить свой zapret с GitHub (со сверкой контрольной суммы). Других программ она не запускает. Удалить её можно в **Настройках** одной кнопкой.

</details>

<a id="antivirus"></a>

<details>
<summary><b>Антивирус ругается на FlowZap или zapret</b></summary>

<br>

Если антивирус показал предупреждение, проверьте, на какой файл оно указывает. Для `FlowZap.exe` версии **1.2.2** доступны [отчёт VirusTotal](https://www.virustotal.com/gui/file/2cf974f2602a7c60fe3e4ff1708bc4557f05416acfe9001c19e7d5a5cad562fb?nocache=1) и [отчёт Kaspersky OpenTIP](https://opentip.kaspersky.com/2CF974F2602A7C60FE3E4FF1708BC4557F05416ACFE9001C19E7D5A5CAD562FB/?tab=upload).

- **Эвристика FlowZap.** Возможны ложные срабатывания: неподписанная программа, которая запускает службу и меняет сетевые настройки, иногда кажется антивирусу подозрительной. Результат может измениться после обновления антивирусных баз или повторной автоматической проверки, даже если раньше срабатываний не было. Проверка конкретной сборки доступна по ссылке выше.
- **zapret.** Сам FlowZap драйверов не содержит — обход делает zapret от Flowseal, который FlowZap скачивает при первом запуске. В него входит драйвер WinDivert, и некоторые антивирусы относят его к «потенциально опасным инструментам» (например, `Not-a-virus:RiskTool…WinDivert`): он умеет перехватывать сетевой трафик, а для обхода это и нужно. Так антивирусы реагируют на zapret и без FlowZap.


</details>

<details>
<summary><b>Не работают онлайн-игры</b></summary>

<br>

Включите **Game Filter** в шапке блока «Пресеты»: TCP — для игр с подключением по TCP, UDP — для большинства онлайн-игр и голоса, «TCP и UDP» — максимальный охват.

</details>

<details>
<summary><b>Как перенести настройки или удалить FlowZap?</b></summary>

<br>

Все настройки — в файле `config.toml` рядом с `FlowZap.exe`. Чтобы удалить FlowZap: в **Настройках** удалите фоновую службу, выключите автозапуск, затем удалите папку с программой.

</details>

<details>
<summary><b>Где логи, если нужно сообщить об ошибке?</b></summary>

<br>

**Настройки → Логи → Открыть папку** — откроется папка `logs` с выделенным файлом `flowzap.log`. Приложите его к [Issue](../../issues/new).

</details>

---

## 🙏 Благодарности

- [Flowseal](https://github.com/Flowseal) — за [zapret-discord-youtube](https://github.com/Flowseal/zapret-discord-youtube) и [tg-ws-proxy](https://github.com/Flowseal/tg-ws-proxy)
- [bol-van](https://github.com/bol-van) — за [zapret](https://github.com/bol-van/zapret), на котором всё построено
- [medvedeff-true](https://github.com/medvedeff-true) — за игровые списки доменов и IP ([ru-gaming-blocklist](https://github.com/medvedeff-true/ru-gaming-blocklist))

---

## 📄 Лицензия

**© 2026 [xxFireflyxx](https://github.com/xxFireflyxx). Все права защищены** — полные условия в файле [LICENSE](LICENSE).

- ✅ Можно бесплатно скачивать FlowZap отсюда или с [GitLab](https://gitlab.com/xx_firefly_xx/flowzap), пользоваться им и делиться ссылкой
- ✅ Можно смотреть код и изучать, как всё устроено
- ❌ Нельзя без разрешения автора копировать код, выкладывать свои сборки и изменённые версии, зарабатывать на программе

Вдохновились идеей и пишете своё? Будет приятно, если упомянете FlowZap в своём README 🙂

<div align="center">

<img src="docs/winter/footer-winter.png" alt="Заснеженный домик, праздничная ёлка и падающая звезда под северным сиянием" width="100%">

**Успели загадать желание?** ✨

Если FlowZap вам пригодился, зажгите ещё одну звёздочку — нажмите **Star** вверху страницы.

*С Новым годом! Пусть те, кто вам дорог, всегда будут на связи.*

</div>

---

<a name="english"></a>

<div align="center">

## 🇬🇧 English

</div>

FlowZap is a Windows app that brings back Discord and YouTube, connects Telegram through a proxy and opens AI services such as ChatGPT and Gemini that block Russia themselves. Under the hood it runs the proven [Flowseal/zapret-discord-youtube](https://github.com/Flowseal/zapret-discord-youtube) bypass and [Flowseal/tg-ws-proxy](https://github.com/Flowseal/tg-ws-proxy); on the surface — three tiles and a couple of clicks. No console, no `.bat` files. The interface is in Russian.

### Features

- 🛡️ **Block bypass** — FlowZap tests every zapret preset against Discord, YouTube, Google and Cloudflare, shows per-service results as colored tags and picks the best one.
- ✍️ **Signed updates** — every FlowZap update is signed by the author; a tampered or corrupted one won't be installed.
- 📢 **Announcements** — important notes from the author appear as a dismissible banner on the home screen; they are signed too, no ads.
- 🌐 **Custom DNS** — click the server name on the home screen to choose a server, then turn on Custom DNS. Access to ChatGPT, Gemini and other services depends on the server you choose. Turning off Custom DNS or exiting FlowZap restores your previous DNS settings, including any addresses you entered manually.
- ✈️ **Telegram Proxy** — built into FlowZap, no extra apps or tray icons; connect Telegram with one button.
- 🔐 **No admin rights** — a small background service (FlowZap Service) is installed once with a single UAC prompt.
- ⬇️ **Downloads everything itself** — zapret is fetched and checksum-verified on first start.
- 🔄 **One-click updates** for FlowZap, zapret and TG Proxy.
- 💾 **Restores state** after a Windows reboot. If Custom DNS was enabled and the network is still connecting, FlowZap retries every 5 seconds for up to a minute. If the connection comes up later, turn Custom DNS on manually.
- 🎮 **Game Filter**, 📱 **proxy for your phone** and 🎨 **six themes**, each with its own live aurora background.
- 🎄 **Holiday lights** — from December 24 through January 14, FlowZap gets a festive look. Stay on the home screen for a while and you might spot something…

### Installation

1. Download `flowzap-vX.X.X.zip` from **[Releases](https://github.com/xxFireflyxx/FlowZap-Zapret-GUI/releases/latest)**.
2. Extract it to any folder, e.g. `C:\FlowZap`.
3. Run **`FlowZap.exe`** — no administrator rights needed.
4. Turn on **«Обход блокировок»** (Block bypass). FlowZap downloads zapret and tests the presets (~1.5 min); accept the one-time background service prompt. Then click **«Использовать»** (Use) on the best preset and turn the switch on again.

If SmartScreen warns you, click **More info → Run anyway** — FlowZap has no paid code-signing certificate yet. On first launch it may appear twice: for FlowZap itself and for the background service.

🛡️ Kaspersky reported no threats in the scanned `FlowZap.exe` from **FlowZap 1.2.2**. [VirusTotal](https://www.virustotal.com/gui/file/2cf974f2602a7c60fe3e4ff1708bc4557f05416acfe9001c19e7d5a5cad562fb?nocache=1) [Kaspersky OpenTIP report](https://opentip.kaspersky.com/2CF974F2602A7C60FE3E4FF1708BC4557F05416ACFE9001C19E7D5A5CAD562FB/?tab=upload) · [Antivirus FAQ](#antivirus)

**Requirements:** 64-bit Windows 10 (version 1809 or later) or Windows 11. An internet connection is required for the initial zapret download.

We recommend 1 GB of available RAM and 200 MB of free disk space for installation and updates.

### License

**© 2026 [xxFireflyxx](https://github.com/xxFireflyxx). All rights reserved** — see [LICENSE](LICENSE). You may download FlowZap for free from here or [GitLab](https://gitlab.com/xx_firefly_xx/flowzap), use it, share the link and read the code. Copying the code, publishing your own builds or modified versions, or making money from the program requires the author's permission.

<p align="center"><em>Happy New Year! Thanks for using FlowZap.</em> 🎄</p>
