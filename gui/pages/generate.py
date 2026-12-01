"""
pages/generate.py — страница «Генерация табеля».

Табели медицинского центра и стоматологии формируются независимо друг от друга, но график у
клиники один общий: из него медцентр берёт всех, кроме стоматологов, а стоматология — только
стоматологов (см. core/dental_filter.py). У каждого режима свой шаблон и свой файл результата.
Режим переключается сверху; месяц, год и общий график — одни на оба режима.

Публичные атрибуты (читаются из CityClinicApp):
    mode            — "medical" или "dental" (текущий режим)
    mode_btn        — переключатель режима
    month_combo     — выпадающий список месяца
    year_entry      — поле года
    src_entry                      — общий график (для обоих режимов)
    tpl_entry / out_entry          — шаблон и результат медцентра
    dental_tpl_entry / dental_out_entry — шаблон и результат стоматологии
    dental_src_entry               — необязательный ОТДЕЛЬНЫЙ график стоматологии
    run_btn         — кнопка запуска
    status_lbl      — метка статуса
    progress        — прогресс-бар
    log_box         — текстовое поле лога
"""
import customtkinter as ctk

from ..themes import T, MONTHS
from ..widgets import UIHelpersMixin

MODES = {"medical": "Медицинский центр", "dental": "Стоматология"}
RUN_TEXT = "⚡   СГЕНЕРИРОВАТЬ ТАБЕЛЬ"


class GeneratePage(ctk.CTkFrame, UIHelpersMixin):
    """Страница генерации: режим, файлы, месяц и запуск."""

    def __init__(self, parent, app):
        ctk.CTkFrame.__init__(self, parent, fg_color="transparent")
        self.app = app
        self._mode = "medical"
        self.grid_columnconfigure(0, weight=1)
        self._build()

    # ── Режим ─────────────────────────────────────────────────────────────────

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        """Показывает файлы выбранного режима. Введённые пути другого режима не теряются."""
        if mode not in MODES:
            mode = "medical"
        self._mode = mode
        self.mode_btn.set(MODES[mode])
        for key, card in self._file_cards.items():
            if key == mode:
                card.grid()
            else:
                card.grid_remove()

    def _on_mode_picked(self, label: str) -> None:
        for key, text in MODES.items():
            if text == label:
                self.set_mode(key)
                return

    # ── Построение ────────────────────────────────────────────────────────────

    def _build(self):
        self._page_title(
            self, "Генерация табеля",
            "Табели медцентра и стоматологии формируются отдельно из общего графика: выберите режим, шаблон и месяц",
        )

        # ── Режим + месяц и год
        top = self._card(self)
        top.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        ti = ctk.CTkFrame(top, fg_color="transparent")
        ti.pack(fill="x", padx=12, pady=8)

        self._flabel(ti, "Табель").pack(side="left")
        self.mode_btn = ctk.CTkSegmentedButton(
            ti, values=list(MODES.values()), command=self._on_mode_picked,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            fg_color=T("BORDER"), selected_color=T("ACCENT"), selected_hover_color=T("ACCENT_LIGHT"),
            unselected_color=T("BG_DEEP"), unselected_hover_color=T("BG_CARD_HVR"),
            text_color=T("TEXT_PRI"), height=34,
        )
        self.mode_btn.pack(side="left", padx=(10, 24))

        self._flabel(ti, "Месяц и год").pack(side="left")
        self.month_combo = self._combo(ti, MONTHS, width=150)
        self.month_combo.set("Март")
        self.month_combo.configure(command=lambda _: self.app._update_out_from_month())
        self.month_combo.pack(side="left", padx=(10, 0))

        self.year_entry = self._entry(ti, placeholder_text="2026", width=80)
        self.year_entry.pack(side="left", padx=(8, 0))
        self.year_entry.bind("<KeyRelease>", lambda _: self.app._update_out_from_month())

        # ── Файлы. График один общий; шаблон и результат — свои у каждого режима (видны по режиму)
        files = self._card(self)
        files.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        files.grid_columnconfigure(1, weight=1)

        self.src_entry = self._file_row(
            files, 0, "Сводный график", "График 2026.xlsx (общий для медцентра и стоматологии)",
            lambda: self.app._pick_open(self.src_entry))
        ctk.CTkFrame(files, height=1, fg_color=T("BORDER")).grid(
            row=1, column=0, columnspan=3, sticky="ew", padx=10, pady=2)

        med = ctk.CTkFrame(files, fg_color="transparent")
        med.grid(row=2, column=0, columnspan=3, sticky="ew")
        med.grid_columnconfigure(1, weight=1)
        self.tpl_entry = self._file_row(
            med, 0, "Шаблон медцентра", "ГРАФИК врачи шаблон.xlsx",
            lambda: self.app._pick_open(self.tpl_entry, update_out=True))
        self.out_entry = self._file_row(
            med, 1, "Сохранить как", "...ГРАФИК врачи.xlsx",
            lambda: self.app._pick_save(self.out_entry), save=True)

        dent = ctk.CTkFrame(files, fg_color="transparent")
        dent.grid(row=2, column=0, columnspan=3, sticky="ew")
        dent.grid_columnconfigure(1, weight=1)
        self.dental_tpl_entry = self._file_row(
            dent, 0, "Шаблон стоматологии", "ГРАФИК стоматология шаблон.xlsx",
            lambda: self.app._pick_open(self.dental_tpl_entry, update_out=True))
        self.dental_out_entry = self._file_row(
            dent, 1, "Сохранить как", "...ГРАФИК стоматология.xlsx",
            lambda: self.app._pick_save(self.dental_out_entry), save=True)
        self.dental_src_entry = self._file_row(
            dent, 2, "Отдельный график", "необязательно: только если у стоматологии свой файл графика",
            lambda: self.app._pick_open(self.dental_src_entry))

        self._file_cards = {"medical": med, "dental": dent}

        # ── Карточка запуска
        run_card = self._card(self)
        run_card.grid(row=4, column=0, sticky="ew", pady=(0, 6))
        run_card.grid_columnconfigure(0, weight=1)

        ri = ctk.CTkFrame(run_card, fg_color="transparent")
        ri.pack(fill="x", padx=12, pady=10)
        ri.grid_columnconfigure(0, weight=1)

        self.run_btn = ctk.CTkButton(
            ri,
            text=RUN_TEXT,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            fg_color=T("ACCENT"),
            hover_color=T("ACCENT_LIGHT"),
            text_color="#FFFFFF",
            height=42,
            corner_radius=9,
            command=self.app._start,
        )
        self.run_btn.grid(row=0, column=0, sticky="ew")

        sf = ctk.CTkFrame(ri, fg_color="transparent")
        sf.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        sf.grid_columnconfigure(1, weight=1)

        self.status_lbl = ctk.CTkLabel(
            sf, text="Ожидание", font=ctk.CTkFont(size=11), text_color=T("TEXT_DIM")
        )
        self.status_lbl.grid(row=0, column=0, sticky="w")

        self.progress = ctk.CTkProgressBar(
            sf, mode="indeterminate", height=2, progress_color=T("ACCENT"), fg_color=T("BORDER")
        )
        self.progress.grid(row=0, column=1, sticky="ew", padx=(12, 0))
        self.progress.set(0)

        # ── Карточка лога
        log_card = self._card(self)
        log_card.grid(row=5, column=0, sticky="nsew")
        self.grid_rowconfigure(5, weight=1)

        lh = ctk.CTkFrame(log_card, fg_color="transparent")
        lh.pack(fill="x", padx=12, pady=(8, 0))
        ctk.CTkLabel(
            lh, text="Лог выполнения", font=ctk.CTkFont(size=13, weight="bold"), text_color=T("TEXT_SEC")
        ).pack(side="left")
        self._ghost_btn(lh, "Очистить", self._clear_log, width=72).pack(side="right")

        self.log_box = ctk.CTkTextbox(
            log_card,
            fg_color=T("BG_DEEP"),
            text_color=T("TEXT_SEC"),
            font=ctk.CTkFont(family="Consolas", size=12),
            border_width=0,
            wrap="word",
        )
        self.log_box.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.log_box.insert("1.0", "Система готова к работе.\n")
        self.log_box.tag_config("body", foreground=T("TEXT_PRI"))
        self.log_box.tag_config("success", foreground=T("SUCCESS"))
        self.log_box.tag_config("error", foreground=T("DANGER"))
        self.log_box.tag_config("warning", foreground=T("WARNING"))
        self.log_box.tag_config("detail", foreground=T("TEXT_DIM"))
        self.log_box.tag_config("dbg", foreground=T("TEXT_DIM"))
        self.log_box.tag_config("stat", foreground=T("ACCENT"))
        self.log_box.tag_config("doc_name", foreground=T("ACCENT_LIGHT"))
        self.log_box.tag_config("days_label", foreground=T("TEXT_SEC"))
        self.log_box.tag_config("days_time", foreground=T("SUCCESS"))
        self.log_box.tag_config("separator", foreground=T("BORDER"))
        self.log_box.configure(state="disabled")

        self.set_mode("medical")

    # ── Действия ──────────────────────────────────────────────────────────────

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def set_status(self, text: str, color=None):
        self.status_lbl.configure(text=text, text_color=color or T("TEXT_DIM"))
