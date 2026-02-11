import pandas as pd
from sklearn.ensemble import RandomForestRegressor, GradientBoostingRegressor
from sklearn.linear_model import LinearRegression
from sklearn.model_selection import train_test_split
from sklearn.metrics import r2_score
import pickle
import os
import matplotlib.pyplot as plt

def train_models():
    data_path = os.path.join('data', 'zone_data.csv')
    
    if not os.path.exists(data_path):
        print(f"Error: {data_path} not found.")
        return

    print("Loading data for multi-variable training...")
    df = pd.read_csv(data_path)

    features = ['lat', 'lon', 'year']
    
    targets = {
        'population': 'model_pop.pkl',
        'pm25': 'model_air.pkl',
        'water_pollution': 'model_water.pkl',
        'water_density': 'model_density.pkl',
        'green_area': 'model_green.pkl'
    }

    if not os.path.exists('model'):
        os.makedirs('model')
        
    if not os.path.exists('static/output'):
        os.makedirs('static/output')

    # Accuracy tracking
    model_scores = {'Random Forest': [], 'Linear Regression': [], 'XGBoost (GradientBoosting)': []}

    for target_col, model_file in targets.items():
        if target_col not in df.columns:
            print(f"Warning: Column {target_col} not found in CSV. Skipping {model_file}.")
            continue
            
        X = df[features]
        y = df[target_col]
        
        # Split for evaluation
        X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)

        # 1. Random Forest (Main Model)
        rf_model = RandomForestRegressor(n_estimators=100, random_state=42)
        rf_model.fit(X, y) # Retrain on full data for app use
        
        # Evaluate RF
        rf_test = RandomForestRegressor(n_estimators=100, random_state=42)
        rf_test.fit(X_train, y_train)
        rf_acc = r2_score(y_test, rf_test.predict(X_test))
        model_scores['Random Forest'].append(rf_acc)

        # 2. Linear Regression (Main Model for Extrapolation)
        lr = LinearRegression()
        lr.fit(X, y)
        lr_acc = r2_score(y_test, lr.predict(X_test)) # Note: evaluating on test split, but training on full for final model
        model_scores['Linear Regression'].append(lr_acc)

        model_path = os.path.join('model', model_file)
        with open(model_path, 'wb') as f:
            pickle.dump(lr, f)
        print(f"Trained & Saved: {model_path} (Target: {target_col})")
        
        # 3. Gradient Boosting (XGBoost substitute)
        gb = GradientBoostingRegressor(random_state=42)
        gb.fit(X_train, y_train)
        gb_acc = r2_score(y_test, gb.predict(X_test))
        model_scores['XGBoost (GradientBoosting)'].append(gb_acc)

    # Generate Comparison Graph
    avg_scores = {k: sum(v)/len(v) for k, v in model_scores.items()}
    
    plt.figure(figsize=(10, 6))
    plt.bar(avg_scores.keys(), avg_scores.values(), color=['#2ecc71', '#3498db', '#e74c3c'])
    plt.ylim(0, 1.0)
    plt.title('Across-Model Accuracy Comparison (R2 Score)')
    plt.ylabel('Average R2 Score')
    plt.grid(axis='y', linestyle='--', alpha=0.7)
    
    for i, v in enumerate(avg_scores.values()):
        plt.text(i, v + 0.01, f"{v:.2f}", ha='center', fontweight='bold')
        
    plt.savefig('static/output/model_comparison.png')
    plt.close()
    print("Model accuracy comparison graph saved.")

if __name__ == "__main__":
    train_models()
