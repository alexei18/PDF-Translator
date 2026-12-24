import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'

export type Ui = 'en' | 'ro' | 'ru'

const en = {
  demoStrip: 'Demo: files are not uploaded or translated here. You see documents translated beforehand with the real app.', demoOpen: 'Open an example', demoPick: 'Pick another example under the page',
  e_demo_only: 'The demo has only the standard translation of the whole document, into the language already selected.', e_demo_edit: 'The demo cannot set changes into the PDF. In the full app the page is updated within seconds.',
  title1: 'Another language.', title2: 'The same page.',
  lead: 'Only the words change. Tables, columns, formulas, stamps and pictures stay exactly where they were.',
  choose: 'Choose a PDF', dropHint: 'or drop it anywhere on the page', limits: 'Up to {mb} MB and {pages} pages',
  dropNow: 'Drop it here', uploading: 'Uploading', opening: 'Opening the file',
  demoHint: 'Drag the knife', original: 'Original', translated: 'Translation',
  demoForm: 'Tax form', demoColumns: 'Table', demoReport: 'Technical report',
  demoNote: 'Public documents, translated with this tool and not touched up.',
  factCutT: 'Cut in, not rebuilt', factCut: 'The letters are lifted out of the PDF and the translation is set in their place, in the same font or its closest match. Everything else in the file is left alone.',
  factCheckT: 'Checked line by line', factCheck: 'Numbers, formulas and formatting are compared with the original. Whatever looks doubtful is marked on the page, and you can correct it there.',
  factScanT: 'Scans too', factScan: 'On scanned pages the text is recognised, cleaned off the image and set again, following the tilt of the paper.',
  factPriceT: 'You see the price first', factPrice: 'Each file shows an estimate before you start. Files are deleted after {h} hours.',
  recent: 'Recent translations', remove: 'Remove from list', pagesN: '{n} pages', pages1: '1 page',
  notConfigured: 'The server has no translation key yet. Set GEMINI_API_KEY and restart it.',
  ticket: 'Job ticket', scannedTag: 'scan', into: 'Translate into', other: 'Other language', quality: 'Quality',
  standard: 'Standard', standardD: 'Accurate and quick. Right for most documents.',
  precise: 'Precise', preciseD: 'A stronger model, then a second reading that corrects the first. For contracts, medical or technical texts.',
  figures: 'Translate the text inside pictures too', figuresD: 'Labels in diagrams and screenshots. Photographs are left alone.',
  more: 'More options', range: 'Pages', rangeAll: 'all, or e.g. 1-5, 8', source: 'Language of the scan', auto: 'Detect automatically',
  notes: 'Notes for the translator', notesPh: 'e.g. informal tone, keep product names in English',
  terms: 'Fixed terms, one per line', termsPh: 'lease = contract de închiriere',
  go: 'Translate into {lang}', about: 'about {x}', back: 'Choose another file', starting: 'Starting',
  password: 'This PDF is protected. Enter its password to open it.', passwordPh: 'Password', open: 'Open',
  stQueued: 'Waiting for a free place', stRead: 'Reading the page', stTranslate: 'Translating', stPolish: 'Fitting long lines', stBuild: 'Setting the text',
  stop: 'Stop', keepOpen: 'You can close this page. The translation continues and stays in the list on the first page.',
  compare: 'Compare', side: 'Side by side', only: 'Translation only', download: 'Download PDF', downloadBi: 'Bilingual PDF',
  newFile: 'New translation', from: 'From', cost: 'Cost', time: 'Time', same: 'Rest of the page', sameD: 'pixels identical outside the text',
  check: 'Worth checking', checkNone: 'Nothing doubtful: numbers, formulas and formatting match the original.',
  isNumbers: 'A number differs', isUntranslated: 'Same as the original', isTags: 'Formatting differs', isEmpty: 'Left in the original',
  glossary: 'Terms used', editHint: 'Click any text on the translated page to correct it.',
  editT: 'Correct the translation', cancel: 'Cancel', keep: 'Keep the change', pending1: '1 change', pendingN: '{n} changes', apply: 'Apply to PDF', discard: 'Discard',
  applying: 'Setting your changes', page: 'Page {n}', copyLink: 'Copy link', copied: 'Link copied',
  sec: '{n} s', min: '{m} min {s} s', fromCache: 'free, from memory', retry: 'Try again', home: 'Back to the start',
  stopped: 'Translation stopped', failed: 'The translation did not finish',
  e_offline: 'The server cannot be reached. Check the connection and try again.', e_too_large: 'The file is larger than {mb} MB.',
  e_too_many_pages: 'The file has more than {pages} pages.', e_not_pdf: 'This file is not a PDF, or it is damaged.',
  e_password_wrong: 'That password does not open the file.', e_gone: 'This file is no longer on the server. Files are deleted after {h} hours.',
  e_bad_pages: 'Check the page range: it must fit the document, e.g. 1-5, 8.', e_rate: 'Too many translations in the last hour. Try again a little later.',
  e_quota: 'The translation service has reached its usage limit. Try again later or raise the limit on the API key.',
  e_llm: 'The translation service did not answer correctly. Try again in a minute.',
  e_no_text: 'No text to translate was found in these pages.', e_restart: 'The server restarted during the translation. Start it again.',
  e_not_configured: 'The server has no translation key yet.', e_internal: 'Something went wrong on the server. Try again; if it repeats, the file may be damaged.',
  e_busy: 'The previous changes are still being applied.', e_password: 'This PDF is protected by a password.',
}
type Dict = typeof en
export type Key = keyof Dict

const ro: Dict = {
  demoStrip: 'Versiune demonstrativă: aici fișierele nu se încarcă și nu se traduc. Vezi documente traduse dinainte cu aplicația reală.', demoOpen: 'Deschide un exemplu', demoPick: 'Alege alt exemplu sub pagină',
  e_demo_only: 'Demonstrația are doar traducerea standard a întregului document, în limba deja selectată.', e_demo_edit: 'În demonstrație modificările nu pot fi culese în PDF. În aplicația completă pagina se actualizează în câteva secunde.',
  title1: 'Altă limbă.', title2: 'Aceeași pagină.',
  lead: 'Se schimbă doar cuvintele. Tabelele, coloanele, formulele, ștampilele și imaginile rămân exact unde erau.',
  choose: 'Alege un PDF', dropHint: 'sau trage-l oriunde pe pagină', limits: 'Până la {mb} MB și {pages} de pagini',
  dropNow: 'Lasă-l aici', uploading: 'Se încarcă', opening: 'Se deschide fișierul',
  demoHint: 'Trage cutterul', original: 'Original', translated: 'Traducere',
  demoForm: 'Formular fiscal', demoColumns: 'Tabel', demoReport: 'Raport tehnic',
  demoNote: 'Documente publice, traduse cu acest instrument și neretușate.',
  factCutT: 'Tăiat, nu refăcut', factCut: 'Literele sunt scoase din PDF, iar traducerea e culeasă în locul lor, cu același font sau cu cel mai apropiat. Restul fișierului rămâne neatins.',
  factCheckT: 'Verificat rând cu rând', factCheck: 'Cifrele, formulele și formatarea sunt comparate cu originalul. Ce pare îndoielnic e marcat pe pagină și poate fi corectat acolo.',
  factScanT: 'Și documente scanate', factScan: 'Pe paginile scanate, textul e recunoscut, șters din imagine și cules din nou, pe aceeași înclinare a foii.',
  factPriceT: 'Vezi prețul dinainte', factPrice: 'Fiecare fișier arată o estimare înainte să pornești. Fișierele se șterg după {h} de ore.',
  recent: 'Traduceri recente', remove: 'Scoate din listă', pagesN: '{n} pagini', pages1: 'o pagină',
  notConfigured: 'Serverul nu are încă o cheie de traducere. Setează GEMINI_API_KEY și repornește-l.',
  ticket: 'Fișa lucrării', scannedTag: 'scanat', into: 'Tradu în', other: 'Altă limbă', quality: 'Calitate',
  standard: 'Standard', standardD: 'Exact și rapid. Potrivit pentru majoritatea documentelor.',
  precise: 'Precis', preciseD: 'Un model mai puternic, apoi o a doua lectură care o corectează pe prima. Pentru contracte, texte medicale sau tehnice.',
  figures: 'Tradu și textul din imagini', figuresD: 'Etichetele din scheme și capturi de ecran. Fotografiile rămân neatinse.',
  more: 'Mai multe opțiuni', range: 'Pagini', rangeAll: 'toate, sau de ex. 1-5, 8', source: 'Limba scanului', auto: 'Detectează automat',
  notes: 'Indicații pentru traducător', notesPh: 'de ex. ton informal, numele produselor rămân în engleză',
  terms: 'Termeni ficși, câte unul pe rând', termsPh: 'lease = contract de închiriere',
  go: 'Tradu în {lang}', about: 'circa {x}', back: 'Alege alt fișier', starting: 'Pornește',
  password: 'Acest PDF e protejat. Scrie parola ca să-l deschizi.', passwordPh: 'Parola', open: 'Deschide',
  stQueued: 'Se așteaptă un loc liber', stRead: 'Se citește pagina', stTranslate: 'Se traduce', stPolish: 'Se potrivesc rândurile lungi', stBuild: 'Se culege textul',
  stop: 'Oprește', keepOpen: 'Poți închide pagina. Traducerea continuă și rămâne în lista de pe prima pagină.',
  compare: 'Compară', side: 'Alăturat', only: 'Doar traducerea', download: 'Descarcă PDF', downloadBi: 'PDF bilingv',
  newFile: 'Traducere nouă', from: 'Din', cost: 'Cost', time: 'Durată', same: 'Restul paginii', sameD: 'pixeli identici în afara textului',
  check: 'De verificat', checkNone: 'Nimic îndoielnic: cifrele, formulele și formatarea corespund cu originalul.',
  isNumbers: 'O cifră diferă', isUntranslated: 'La fel ca originalul', isTags: 'Formatarea diferă', isEmpty: 'Rămas în original',
  glossary: 'Termeni folosiți', editHint: 'Apasă pe orice text din pagina tradusă ca să-l corectezi.',
  editT: 'Corectează traducerea', cancel: 'Renunță', keep: 'Păstrează modificarea', pending1: 'o modificare', pendingN: '{n} modificări', apply: 'Aplică în PDF', discard: 'Anulează',
  applying: 'Se culeg modificările tale', page: 'Pagina {n}', copyLink: 'Copiază linkul', copied: 'Link copiat',
  sec: '{n} s', min: '{m} min {s} s', fromCache: 'gratuit, din memorie', retry: 'Încearcă din nou', home: 'Înapoi la început',
  stopped: 'Traducere oprită', failed: 'Traducerea nu s-a terminat',
  e_offline: 'Serverul nu răspunde. Verifică conexiunea și încearcă din nou.', e_too_large: 'Fișierul depășește {mb} MB.',
  e_too_many_pages: 'Fișierul are peste {pages} de pagini.', e_not_pdf: 'Fișierul nu e PDF sau e deteriorat.',
  e_password_wrong: 'Parola nu deschide fișierul.', e_gone: 'Fișierul nu mai e pe server. Fișierele se șterg după {h} de ore.',
  e_bad_pages: 'Verifică paginile: trebuie să existe în document, de ex. 1-5, 8.', e_rate: 'Prea multe traduceri în ultima oră. Încearcă puțin mai târziu.',
  e_quota: 'Serviciul de traducere a atins limita de utilizare. Încearcă mai târziu sau mărește limita cheii API.',
  e_llm: 'Serviciul de traducere nu a răspuns corect. Încearcă din nou peste un minut.',
  e_no_text: 'În aceste pagini nu s-a găsit text de tradus.', e_restart: 'Serverul a repornit în timpul traducerii. Pornește-o din nou.',
  e_not_configured: 'Serverul nu are încă o cheie de traducere.', e_internal: 'Ceva n-a mers pe server. Încearcă din nou; dacă se repetă, fișierul poate fi deteriorat.',
  e_busy: 'Modificările anterioare încă se aplică.', e_password: 'Acest PDF e protejat cu parolă.',
}

const ru: Dict = {
  demoStrip: 'Демоверсия: файлы здесь не загружаются и не переводятся. Вы видите документы, заранее переведённые настоящим приложением.', demoOpen: 'Открыть пример', demoPick: 'Другой пример можно выбрать под страницей',
  e_demo_only: 'В демоверсии есть только стандартный перевод всего документа на уже выбранный язык.', e_demo_edit: 'В демоверсии правки нельзя внести в PDF. В полном приложении страница обновляется за несколько секунд.',
  title1: 'Другой язык.', title2: 'Та же страница.',
  lead: 'Меняются только слова. Таблицы, колонки, формулы, печати и рисунки остаются ровно там, где были.',
  choose: 'Выбрать PDF', dropHint: 'или перетащите его на страницу', limits: 'До {mb} МБ и {pages} страниц',
  dropNow: 'Отпустите здесь', uploading: 'Загрузка', opening: 'Файл открывается',
  demoHint: 'Потяните нож', original: 'Оригинал', translated: 'Перевод',
  demoForm: 'Налоговая форма', demoColumns: 'Таблица', demoReport: 'Технический отчёт',
  demoNote: 'Открытые документы, переведены этим инструментом без ретуши.',
  factCutT: 'Вырезано, а не свёрстано заново', factCut: 'Буквы вынимаются из PDF, а перевод набирается на их месте тем же или самым близким шрифтом. Остальное в файле не меняется.',
  factCheckT: 'Проверено построчно', factCheck: 'Числа, формулы и оформление сверяются с оригиналом. Сомнительные места отмечены на странице, и их можно исправить там же.',
  factScanT: 'И сканы тоже', factScan: 'На сканах текст распознаётся, стирается с изображения и набирается заново с тем же наклоном листа.',
  factPriceT: 'Цена видна заранее', factPrice: 'Для каждого файла есть оценка до запуска. Файлы удаляются через {h} ч.',
  recent: 'Недавние переводы', remove: 'Убрать из списка', pagesN: '{n} стр.', pages1: '1 стр.',
  notConfigured: 'На сервере ещё нет ключа для перевода. Задайте GEMINI_API_KEY и перезапустите его.',
  ticket: 'Карточка заказа', scannedTag: 'скан', into: 'Перевести на', other: 'Другой язык', quality: 'Качество',
  standard: 'Стандарт', standardD: 'Точно и быстро. Подходит для большинства документов.',
  precise: 'Точный', preciseD: 'Более сильная модель и второе чтение, которое исправляет первое. Для договоров, медицинских и технических текстов.',
  figures: 'Переводить и текст на рисунках', figuresD: 'Подписи на схемах и снимках экрана. Фотографии не меняются.',
  more: 'Ещё параметры', range: 'Страницы', rangeAll: 'все, или напр. 1-5, 8', source: 'Язык скана', auto: 'Определить автоматически',
  notes: 'Указания переводчику', notesPh: 'напр. неформальный тон, названия продуктов на английском',
  terms: 'Термины, по одному в строке', termsPh: 'lease = договор аренды',
  go: 'Перевести: {lang}', about: 'около {x}', back: 'Выбрать другой файл', starting: 'Запуск',
  password: 'Этот PDF защищён. Введите пароль, чтобы открыть его.', passwordPh: 'Пароль', open: 'Открыть',
  stQueued: 'Ожидание свободного места', stRead: 'Чтение страницы', stTranslate: 'Перевод', stPolish: 'Подгонка длинных строк', stBuild: 'Набор текста',
  stop: 'Остановить', keepOpen: 'Страницу можно закрыть. Перевод продолжится и останется в списке на главной.',
  compare: 'Сравнить', side: 'Рядом', only: 'Только перевод', download: 'Скачать PDF', downloadBi: 'Двуязычный PDF',
  newFile: 'Новый перевод', from: 'С языка', cost: 'Стоимость', time: 'Время', same: 'Остальная страница', sameD: 'пикселей вне текста совпадают',
  check: 'Стоит проверить', checkNone: 'Сомнительных мест нет: числа, формулы и оформление совпадают с оригиналом.',
  isNumbers: 'Число отличается', isUntranslated: 'Как в оригинале', isTags: 'Оформление отличается', isEmpty: 'Оставлено в оригинале',
  glossary: 'Использованные термины', editHint: 'Нажмите на любой текст перевода, чтобы исправить его.',
  editT: 'Исправить перевод', cancel: 'Отмена', keep: 'Сохранить правку', pending1: '1 правка', pendingN: 'Правок: {n}', apply: 'Внести в PDF', discard: 'Сбросить',
  applying: 'Правки набираются', page: 'Страница {n}', copyLink: 'Копировать ссылку', copied: 'Ссылка скопирована',
  sec: '{n} с', min: '{m} мин {s} с', fromCache: 'бесплатно, из памяти', retry: 'Повторить', home: 'На главную',
  stopped: 'Перевод остановлен', failed: 'Перевод не завершён',
  e_offline: 'Сервер недоступен. Проверьте соединение и повторите.', e_too_large: 'Файл больше {mb} МБ.',
  e_too_many_pages: 'В файле больше {pages} страниц.', e_not_pdf: 'Это не PDF, или файл повреждён.',
  e_password_wrong: 'Этот пароль не подходит.', e_gone: 'Файла больше нет на сервере. Файлы удаляются через {h} ч.',
  e_bad_pages: 'Проверьте страницы: они должны быть в документе, напр. 1-5, 8.', e_rate: 'Слишком много переводов за час. Попробуйте чуть позже.',
  e_quota: 'Сервис перевода достиг лимита. Попробуйте позже или увеличьте лимит ключа API.',
  e_llm: 'Сервис перевода ответил с ошибкой. Повторите через минуту.',
  e_no_text: 'На этих страницах нет текста для перевода.', e_restart: 'Сервер перезапустился во время перевода. Запустите его снова.',
  e_not_configured: 'На сервере ещё нет ключа для перевода.', e_internal: 'Ошибка на сервере. Повторите; если не поможет, файл может быть повреждён.',
  e_busy: 'Предыдущие правки ещё вносятся.', e_password: 'Этот PDF защищён паролем.',
}

const dict = { en, ro, ru }
type Vars = Record<string, string | number>
type I18n = {
  ui: Ui; setUi: (u: Ui) => void; t: (k: Key, v?: Vars) => string; err: (code: string) => string
  lang: (code: string) => string; money: (x: number) => string; num: (x: number, d?: number) => string
}
const Ctx = createContext<I18n | null>(null)
export const useI18n = () => useContext(Ctx)!
const STORE = 'pdf_translator_lang'

function first(): Ui {
  let s: string | null = null
  try { s = localStorage.getItem(STORE) } catch { /* private mode */ }
  const c = (s ?? navigator.language).slice(0, 2)
  return c === 'ro' || c === 'ru' ? c : 'en'
}

export function I18nProvider({ vars, children }: { vars: Vars; children: ReactNode }) {
  const [ui, setUi] = useState<Ui>(first)
  useEffect(() => {
    document.documentElement.lang = ui
    try { localStorage.setItem(STORE, ui) } catch { /* private mode */ }
  }, [ui])
  const value = useMemo<I18n>(() => {
    const t = (k: Key, v: Vars = {}) => dict[ui][k].replace(/\{(\w+)\}/g, (_, n: string) => String(v[n] ?? vars[n] ?? ''))
    const names = new Intl.DisplayNames([ui], { type: 'language' })
    return {
      ui, setUi, t,
      err: (c) => t((`e_${c}` in en ? `e_${c}` : 'e_internal') as Key),
      lang: (c) => { try { return names.of(c) ?? c } catch { return c } },
      num: (x, d = 0) => new Intl.NumberFormat(ui, { maximumFractionDigits: d }).format(x),
      money: (x) => new Intl.NumberFormat(ui, {
        style: 'currency', currency: 'USD', currencyDisplay: 'narrowSymbol',
        minimumFractionDigits: 2, maximumFractionDigits: x < 0.1 ? 3 : 2,
      }).format(x > 0 && x < 0.001 ? 0.001 : x),
    }
  }, [ui, vars])
  return <Ctx value={value}>{children}</Ctx>
}
