
import pickle
import pandas as pd
import os

# Load model
model_path = 'model/model_pop.pkl'
if not os.path.exists(model_path):
    print("Model not found")
    exit()

with open(model_path, 'rb') as f:
    model = pickle.load(f)

# Predict for existing year (2025) and future years
lat, lon = 12.9698, 77.7499 # Whitefield
years = [2025, 2026, 2030, 2050]

for y in years:
    inp = pd.DataFrame([{'lat': lat, 'lon': lon, 'year': y}])
    pred = model.predict(inp)[0]
    print(f"Year {y}: {pred}")
