import tkinter as tk
from tkinter import ttk
import pandas as pd

# --- Configuration ---
VOLUME_REPORT_FILE = 'scout_volume_report.csv'

# --- Application ---

def format_value(value):
    """
    Formats a value for display.
    - If it's a number, format as integer with commas.
    - Otherwise, return as a string.
    """
    if pd.api.types.is_numeric_dtype(type(value)):
        # Format as integer (no decimals) with thousands comma
        return f"{value:,.0f}"
    return str(value)

class CsvViewer(tk.Tk):
    """A simple CSV viewer with sortable columns."""

    def __init__(self, filepath, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.title(f"Volume Report Viewer - {filepath}")
        self.geometry("900x600") # Made window a bit wider

        self.filepath = filepath
        self.df = self.load_data()

        if self.df is None:
            label = ttk.Label(self, text=f"Error: Could not load file '{filepath}'.\nDid you run scout_analyzer.py first?", font=("Arial", 14))
            label.pack(pady=50, padx=50)
            return

        self.create_widgets()
        self.populate_treeview()

    def load_data(self):
        """Loads the CSV file into a pandas DataFrame."""
        try:
            # We load the data raw, without rounding
            df = pd.read_csv(self.filepath)
            return df
        except FileNotFoundError:
            return None

    def create_widgets(self):
        """Creates the main Treeview table and scrollbars."""
        frame = ttk.Frame(self, padding="10")
        frame.pack(expand=True, fill='both')

        # --- Create Treeview ---
        self.tree = ttk.Treeview(frame)

        # Define columns
        self.tree["columns"] = list(self.df.columns)
        self.tree["show"] = "headings"  # Hide the default first column

        # Create column headings
        for col in self.tree["columns"]:
            # Check if column is numeric to right-align it
            is_numeric = pd.api.types.is_numeric_dtype(self.df[col])
            anchor = 'e' if is_numeric else 'w' # 'e' = east/right align

            self.tree.heading(
                col,
                text=col,
                anchor=anchor, # Use the calculated anchor
                command=lambda c=col: self.sort_by_column(c, reverse=False)
            )
            # Give numeric columns a standard width and alignment
            if is_numeric:
                self.tree.column(col, anchor=anchor, width=140)
            else:
                self.tree.column(col, anchor=anchor, width=200) # Give name col more space

        # --- Add Scrollbars ---
        v_scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        h_scroll = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set)

        # Pack layout
        v_scroll.pack(side='right', fill='y')
        h_scroll.pack(side='bottom', fill='x')
        self.tree.pack(side='left', fill='both', expand=True)

    def populate_treeview(self, sort_by=None, reverse=False):
        """
        Fills the table with *formatted* data from the DataFrame.
        Sorting is done on the *raw data* in self.df.
        """

        # Clear existing data
        for row in self.tree.get_children():
            self.tree.delete(row)

        # --- SORTING LOGIC ---
        # Sorting happens on the *raw data* in self.df, so it's numeric
        if sort_by:
            df_sorted = self.df.sort_values(by=sort_by, ascending=not reverse)
            # Update the column heading command to toggle sort order
            self.tree.heading(
                sort_by,
                command=lambda c=sort_by: self.sort_by_column(c, reverse=not reverse)
            )
        else:
            df_sorted = self.df

        # --- FORMATTING AND INSERTING ---
        # Insert new data, applying formatting *only* for display
        for index, row in df_sorted.iterrows():
            # Apply formatting to each value in the row
            formatted_values = [format_value(v) for v in row]
            self.tree.insert("", "end", values=formatted_values)

    def sort_by_column(self, col, reverse=False):
        """Handler for when a column header is clicked."""
        # This re-runs the populate function, which sorts the raw
        # DataFrame and then re-formats/re-inserts the values.
        self.populate_treeview(sort_by=col, reverse=reverse)


if __name__ == "__main__":
    app = CsvViewer(VOLUME_REPORT_FILE)
    app.mainloop()
