"""Optional, local stack annotation inside the existing wallet audit."""
from datetime import datetime
import tkinter as tk

from PIL import Image, ImageTk

from wallet_panel import BG, HEADER, RULE, GOLD, TEXT, MUTED, TEAL, AMBER


class StackPanel(tk.Frame):
    def __init__(self, parent, reviews):
        super().__init__(parent, bg=HEADER, width=759, height=154 if reviews.view else 35)
        self.reviews = reviews
        self.view = reviews.view
        self.index = 0
        self.pack(fill="x", pady=(0, 6))
        self.regular = ("Segoe UI", -14)
        self.strong = ("Segoe UI", -14, "bold")
        self.history = tk.Menubutton(self, text="Saved labels", font=self.regular,
                                     bg=RULE, fg=TEXT, relief="flat")
        self.history.place(x=627, y=5, width=121, height=25)
        self.menu = tk.Menu(self.history, tearoff=False, font=self.regular)
        self.history.configure(menu=self.menu)
        self.feedback = self.line(121 if self.view else 5, MUTED)
        if self.view:
            self.image = tk.Label(self, bg=HEADER)
            self.image.place(x=9, y=9, width=136, height=136)
            self.title = self.line(6, GOLD, 460, self.strong)
            self.prompt = self.line(32, TEXT)
            self.amount = tk.Entry(self, width=5, font=self.strong, bg=BG, fg=TEXT, insertbackground=TEXT,
                                   justify="center", relief="flat")
            self.amount.place(x=160, y=61, width=70, height=29)
            self.button("Confirm this stack", self.confirm, 240, 160, GOLD)
            self.undo = self.button("Undo", self.forget, 409, 78)
            if len(self.view.stack_tiles) > 1:
                self.step = self.button("Next", self.next, 498, 130)
            self.result = self.line(95, TEAL, 590, self.strong)
        self.show()

    def line(self, y, color, width=590, font=None):
        label = tk.Label(self, font=font or self.regular, fg=color, bg=HEADER, anchor="w")
        label.place(x=160 if self.view else 10, y=y, width=width, height=24)
        return label

    def button(self, label, action, x, width, bg=RULE):
        button = tk.Button(self, text=label, font=self.strong, command=action,
                           bg=bg, fg=BG if bg == GOLD else TEXT, relief="flat")
        button.place(x=x, y=61, width=width, height=29)
        return button

    def show(self):
        labels = self.reviews.labels
        self.menu.delete(0, "end")
        for key, row in reversed(labels.items()):
            caption = f"Forget {row['name']} × {row['count']}   ·   {row['place']}   ·   {key[:7]}"
            self.menu.add_command(label=caption, command=lambda k=key: self.forget(k))
        self.history.configure(state="normal" if labels else "disabled")
        if not self.view:
            self.feedback.configure(text=self.reviews.error or "Forget a saved stack label here. Wallet balances stay unchanged.")
            return
        tiles = self.view.stack_tiles
        self.tile = tile = tiles[self.index]
        stamp = datetime.fromisoformat(tile.at).astimezone().strftime("%m/%d %H:%M:%S")
        where = "Currency" if tile.place == "Tab" else tile.place
        self.title.configure(text=f"{tile.name}    ·    {where}    ·    {stamp}")
        image = Image.frombytes("RGB", (68, 68), tile.rgb).resize((136, 136), Image.Resampling.NEAREST)
        self.photo = ImageTk.PhotoImage(image, master=self)
        self.image.configure(image=self.photo)
        if len(tiles) > 1:
            self.step.configure(text=f"Next   {self.index+1} / {len(tiles)}")
        n = self.reviews.counts.get(tile)
        self.amount.delete(0, "end")
        if n or tile.suggestion:
            self.amount.insert(0, str(n or tile.suggestion))
        prompt = "Enter only a fully visible count. This entry applies to the pictured stack once."
        if tile.suggestion and not self.reviews.error:
            prompt = (f"Suggested {tile.suggestion}   ·   Confirm to remember this exact image. Other entries apply once."
                      if not n else f"Suggested {tile.suggestion}   ·   Already reviewed. Changing the count removes the label.")
        self.prompt.configure(text=prompt)
        self.undo.configure(state="normal" if n or tile.key in labels else "disabled")
        split = self.reviews.split(tile.name)
        result = "Check the tier and the last digit. Skip if covered."
        if n:
            mode = "Saved label" if tile.key in labels else "This view"
            extra = (f"{split[0]} stash + {split[1]} bag = {sum(split)} visible"
                     if split else "Other amounts uncertain")
            result = f"Manual   ·   {mode} × {n}    ·    {extra}"
        self.result.configure(text=result, fg=TEAL if n else MUTED)
        self.feedback.configure(fg=MUTED, text=self.reviews.error or
                                "Close when done. This snapshot leaves saved balances and funds unchanged.")

    def next(self):
        self.index = (self.index + 1) % len(self.view.stack_tiles)
        self.show()

    def confirm(self):
        text = self.amount.get().strip()
        try:
            self.reviews.confirm(self.view, self.tile,
                                 int(text) if text.isascii() and text.isdigit() and len(text) <= 4 else None)
        except ValueError as error:
            self.feedback.configure(text=str(error), fg=AMBER)
            return
        except OSError:
            self.feedback.configure(text="Could not save the label. No changes made.", fg=AMBER)
            return
        self.show()

    def forget(self, key=None):
        try:
            self.reviews.forget(key or self.tile.key)
        except OSError:
            self.feedback.configure(text="Could not remove the label. No changes made.", fg=AMBER)
            return
        self.show()
        self.feedback.configure(text="Label removed. Saved balances and other readings are unchanged.", fg=TEAL)
