import pandas as pd
import numpy as np
import json
import pytz
from datetime import datetime

# --- Configuration ---

# File paths
INPUT_FILE = 'scout_macro_data.csv'
OUTPUT_FILE = 'scout_recommendations.json'
VOLUME_REPORT_FILE = 'scout_volume_report.csv'

# Analysis Parameters
BENCHMARK_CURRENCY = 'Divine Orb'
LOOKBACK_HOURS = 2 * 24  # 7 days
TIMEZONE = 'America/Chicago'
MIN_AVG_VOLUME_THRESHOLD = 3750  # Filter out low-liquidity pairs
TOP_N_VOLATILE_PAIRS = 25       # How many hot pairs to check for triangles

# --- Script ---

def load_and_clean_data(filepath):
    """
    Loads the scout macro data, cleans it, and filters for the lookback period
    in Central Time.
    """
    print(f"Loading and cleaning data from {filepath}...")

    # Handle the "0E-8" notation by treating it as a NaN value
    df = pd.read_csv(filepath, na_values=['0E-8'])

    # Fill NaNs created from "0E-8" or missing data with 0
    df = df.fillna(0)

    # Convert timestamps
    # 1. Convert timestamp column to datetime objects (aware of UTC)
    df['timestamp_utc'] = pd.to_datetime(df['timestamp_utc'], utc=True)

    # 2. Convert from UTC to the user's specified Central Time
    ct_timezone = pytz.timezone(TIMEZONE)
    df['timestamp_ct'] = df['timestamp_utc'].dt.tz_convert(ct_timezone)

    # Filter for the lookback period in Central Time
    ct_now = datetime.now(ct_timezone)
    cutoff_time_ct = ct_now - pd.Timedelta(hours=LOOKBACK_HOURS)

    df = df[df['timestamp_ct'] >= cutoff_time_ct].copy()

    # Ensure numeric types for price and volume
    df['c1_relative_price'] = pd.to_numeric(df['c1_relative_price'])
    df['c1_volume_traded'] = pd.to_numeric(df['c1_volume_traded'])

    # Sort by time to make 'first' and 'last' predictable
    df = df.sort_values(by='timestamp_ct')

    print(f"Loaded {len(df)} records from the last {LOOKBACK_HOURS} hours.")
    return df

def normalize_prices(df):
    """
    Normalizes all pair prices to be in terms of the BENCHMARK_CURRENCY.

    This is the "Step 0" we discussed. It finds the conversion rates
    (e.g., Price(Exalted, in Divine)) and uses them to convert all
    other pair prices.

    *** UPDATED WITH FORWARD-FILL AND BUGFIX IN HELPER FUNCTION ***
    """
    print(f"Normalizing all prices to {BENCHMARK_CURRENCY}...")

    # 1. Find all pairs benchmarked against our target (e.g., "Exalted / Divine")
    df_divine_pairs = df[df['c2_name'] == BENCHMARK_CURRENCY].copy()

    # 2. Create a conversion rate table:
    #    Index = timestamp_ct
    #    Columns = Currency names (e.g., "Exalted Orb", "Chaos Orb")
    #    Values = Price(Currency, in Divine Orb)
    conversion_rates = df_divine_pairs.pivot(
        index='timestamp_ct',
        columns='c1_name',
        values='c1_relative_price'
    )

    # 3. Add the benchmark currency to itself (Price is 1)
    conversion_rates[BENCHMARK_CURRENCY] = 1.0

    # 4. Re-index and Forward-Fill
    all_timestamps = df['timestamp_ct'].unique()
    all_timestamps = sorted(all_timestamps)

    conversion_rates = conversion_rates.reindex(all_timestamps)
    conversion_rates = conversion_rates.ffill()
    conversion_rates = conversion_rates.bfill()

    # 5. Merge these *filled* conversion rates back into the main dataframe
    df = pd.merge(
        df,
        conversion_rates,
        left_on='timestamp_ct',
        right_index=True, # Merge on the dataframe's index
        how='left',
        suffixes=('', '_rate')
    )

    # 6. Define the normalization function
    def calculate_normalized_price(row):
        """
        Calculates: Price(C1, in C2) * Price(C2, in Divine) = Price(C1, in Divine)
        """
        c1_price_in_c2 = row['c1_relative_price']
        c2_name = row['c2_name'] # e.g., "Exalted Orb"

        # The merge adds columns like "Exalted Orb", not "Exalted Orb_rate".
        # We must look for the correct column name, which is just c2_name.
        conversion_rate_col = c2_name

        if conversion_rate_col not in row or pd.isna(row[conversion_rate_col]):
            # This check will now fail *only if* the c2 currency
            # (e.g. "Albino Rhoa Feather") was *never* paired
            # against "Divine Orb" in the entire 7-day period.
            return pd.NA

        conversion_rate = row[conversion_rate_col]

        if conversion_rate == 0:
            return 0.0 # Avoid division by zero, treat as 0

        return c1_price_in_c2 * conversion_rate

    # 7. Apply the function to get the normalized price for C1
    df['c1_price_in_divine'] = df.apply(calculate_normalized_price, axis=1)

    # 8. Drop any rows where normalization *still* failed
    df = df.dropna(subset=['c1_price_in_divine'])

    print(f"Price normalization complete. {len(df)} records normalized.")
    return df

def calculate_pair_metrics(df_normalized, volume_report_filepath):
    """
    Calculates volatility and volume metrics for each *pair*.
    This is the "Hot Pairs" step.

    *** UPDATED to generate a top 100 volume report CSV ***
    """
    print("Calculating volatility and volume metrics for all pairs...")

    # Create a unique, sortable pair name
    df_normalized['pair_name'] = df_normalized.apply(
        lambda row: " / ".join(sorted([row['c1_name'], row['c2_name']])),
        axis=1
    )

    # Group by the new unique pair name
    grouped = df_normalized.groupby('pair_name')

    # Get metrics
    metrics = pd.DataFrame(index=grouped.groups.keys())

    # --- NEW: Expanded Volume Metrics ---
    # Note: We are analyzing c1_volume_traded from the CSV
    metrics['mean_hourly_volume'] = grouped['c1_volume_traded'].mean()
    metrics['min_hourly_volume'] = grouped['c1_volume_traded'].min()
    metrics['max_hourly_volume'] = grouped['c1_volume_traded'].max()
    metrics['total_volume'] = grouped['c1_volume_traded'].sum()
    metrics['data_points'] = grouped.size()
    # --- END NEW ---

    # --- NEW: Save Top 100 Volume Report ---
    print(f"Generating top 100 volume report at {volume_report_filepath}...")
    report_cols = [
        'mean_hourly_volume',
        'min_hourly_volume',
        'max_hourly_volume',
        'total_volume',
        'data_points'
    ]
    volume_report_df = metrics[report_cols].sort_values(
        by='mean_hourly_volume',
        ascending=False
    )
    # Save the top 100 rows to the CSV file
    volume_report_df.head(100).to_csv(volume_report_filepath, float_format='%.2f')
    print("Volume report saved.")
    # --- END NEW ---

    # Get earliest and latest *normalized* prices for volatility
    metrics['earliest_price_norm'] = grouped['c1_price_in_divine'].first()
    metrics['latest_price_norm'] = grouped['c1_price_in_divine'].last()

    # Calculate price change % (volatility)
    metrics['volatility_pct'] = (
        (metrics['latest_price_norm'] - metrics['earliest_price_norm']) /
        metrics['earliest_price_norm']
    )

    # Clean up infinities (from 0 denominator) and NaNs
    metrics = metrics.replace([np.inf, -np.inf], pd.NA)
    metrics = metrics.dropna(subset=['volatility_pct'])

    # Create absolute volatility for ranking
    metrics['abs_volatility'] = metrics['volatility_pct'].abs()

    # Filter for liquidity
    # *** UPDATED to use new column name ***
    liquid_metrics = metrics[
        metrics['mean_hourly_volume'] >= MIN_AVG_VOLUME_THRESHOLD
    ].copy()

    # Sort by volatility
    liquid_metrics = liquid_metrics.sort_values(by='abs_volatility', ascending=False)

    if liquid_metrics.empty:
        print("No liquid pairs found to analyze for volatility.")
        return liquid_metrics

    print(f"Found {len(liquid_metrics)} liquid pairs. Top volatile pair: {liquid_metrics.iloc[0].name} ({liquid_metrics.iloc[0]['volatility_pct']:.2%})")
    return liquid_metrics

def find_triangles(df_metrics):
    """
    The "Triangle Hunter" step.

    Iterates through the most volatile pairs and searches for two
    other liquid pairs that form a complete triangle.
    """
    print(f"Hunting for triangles in top {TOP_N_VOLATILE_PAIRS} volatile pairs...")

    recommendations = []
    processed_currencies = set()

    # Get a set of all available liquid pairs for fast lookups
    all_liquid_pairs = set(df_metrics.index)

    # Get a set of all unique currencies involved in liquid pairs
    all_currencies = set()
    for pair_name in all_liquid_pairs:
        c1, c2 = pair_name.split(' / ')
        all_currencies.add(c1)
        all_currencies.add(c2)

    # Iterate through the top N most volatile pairs
    for hot_pair_name, hot_pair_stats in df_metrics.head(TOP_N_VOLATILE_PAIRS).iterrows():

        A, B = hot_pair_name.split(' / ')

        # If we've already recommended a triangle with A or B, skip
        if A in processed_currencies or B in processed_currencies:
            continue

        # Now, search for a third currency C that connects A and B
        for C in all_currencies:
            if C == A or C == B:
                continue

            # Define the other two legs of the triangle (sorted names)
            pair_BC = " / ".join(sorted([B, C]))
            pair_CA = " / ".join(sorted([C, A]))

            # Check if these two connecting legs are also in our liquid set
            if pair_BC in all_liquid_pairs and pair_CA in all_liquid_pairs:

                # --- We found a triangle! ---
                vol_pct = hot_pair_stats['volatility_pct']
                reason = (
                    f"High volatility in primary pair {hot_pair_name} ({vol_pct:+.2%}). "
                    f"Liquid connecting pairs {pair_BC} and {pair_CA} were also found."
                )

                recommendations.append({
                    "currencies_to_scan": [A, B, C],
                    "primary_hot_pair": hot_pair_name,
                    "primary_metric": f"{vol_pct:+.2%}",
                    "reason": reason
                })

                # Add all 3 currencies to 'processed' so we don't
                # recommend this triangle again (e.g., starting from pair_BC)
                processed_currencies.add(A)
                processed_currencies.add(B)
                processed_currencies.add(C)

                print(f"  > Found Triangle: {A}, {B}, {C}")

                # Break from the inner loop (C) and move to the next hot pair
                break

    print(f"Triangle hunt complete. Found {len(recommendations)} recommendations.")
    return recommendations

def save_recommendations(recommendations, filepath):
    """
    Saves the final list of recommendations to the JSON report file.
    """
    print(f"Saving recommendations to {filepath}...")

    ct_timezone = pytz.timezone(TIMEZONE)
    ct_now = datetime.now(ct_timezone)

    output_data = {
        "analysis_timestamp_ct": ct_now.isoformat(),
        "analysis_timezone": TIMEZONE,
        "lookback_hours": LOOKBACK_HOURS,
        "min_avg_volume": MIN_AVG_VOLUME_THRESHOLD,
        "recommended_triangles": recommendations
    }

    with open(filepath, 'w') as f:
        json.dump(output_data, f, indent=4)

    print("Save complete.")

def main():
    """
    Main execution pipeline for the scout analyzer.
    """
    print("--- Starting Scout Analyzer ---")

    # Step 1: Load and clean data
    df = load_and_clean_data(INPUT_FILE)
    if df.empty:
        print("No recent data found. Exiting.")
        return

    # Step 2: Normalize prices to Divine Orbs
    df_normalized = normalize_prices(df)
    if df_normalized.empty:
        print("Price normalization failed (e.g., missing benchmark data). Exiting.")
        return

    # Step 3: Calculate volatility and volume metrics
    df_metrics = calculate_pair_metrics(df_normalized, VOLUME_REPORT_FILE)

    if df_metrics.empty:
        print(f"No pairs found meeting minimum volume: {MIN_AVG_VOLUME_THRESHOLD}. Exiting.")
        return

    # Step 4: Find triangles
    recommendations = find_triangles(df_metrics)

    # Step 5: Save the report
    save_recommendations(recommendations, OUTPUT_FILE)

    print("--- Scout Analyzer finished successfully. ---")

if __name__ == "__main__":
    main()
