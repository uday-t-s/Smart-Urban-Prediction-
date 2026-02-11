from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file, jsonify
import sqlite3
import os
from werkzeug.security import generate_password_hash, check_password_hash
import threading
import time
import json
import requests

app = Flask(__name__)
app.secret_key = 'urban_prediction_secret_key_123'  # Change this for production
app.config['UPLOAD_FOLDER'] = 'data'
app.config['DB_PATH'] = 'database.db'

def get_db_connection():
    conn = sqlite3.connect(app.config['DB_PATH'])
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    if not os.path.exists(app.config['DB_PATH']):
        conn = get_db_connection()
        with conn:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user'
                )
            ''')
            # activity logs for auditing (who did what)
            conn.execute('''
                CREATE TABLE IF NOT EXISTS activity_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    username TEXT,
                    action TEXT,
                    zone TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # table to store user-submitted interests (buyers/users asking for help in an area)
            conn.execute('''
                CREATE TABLE IF NOT EXISTS user_interests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT,
                    email TEXT,
                    phone TEXT,
                    area TEXT,
                    message TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # Create default admin
            admin_pass = generate_password_hash('admin123')
            try:
                conn.execute('INSERT INTO users (username, password, role) VALUES (?, ?, ?)', 
                             ('admin', admin_pass, 'admin'))
            except sqlite3.IntegrityError:
                pass
        conn.close()
        print("Database initialized.")

with app.app_context():
    init_db()

# Ensure required tables exist even when the DB file already existed (idempotent)
def ensure_db_tables():
    conn = get_db_connection()
    with conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                action TEXT,
                zone TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS user_interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                email TEXT,
                phone TEXT,
                area TEXT,
                message TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
    conn.close()

with app.app_context():
    ensure_db_tables()

@app.route('/')
def index():
    return render_template('landing.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        
        conn = get_db_connection()
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()
        
        if user and check_password_hash(user['password'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['role'] = user['role']
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid username or password')
            
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        hashed_pw = generate_password_hash(password)
        
        conn = get_db_connection()
        try:
            conn.execute('INSERT INTO users (username, password, role) VALUES (?, ?, ?)',
                         (username, hashed_pw, 'user'))
            conn.commit()
            flash('Registration successful! Please login.')
            return redirect(url_for('login'))
        except sqlite3.IntegrityError:
            flash('Username already exists!')
        finally:
            conn.close()
            
    return render_template('register.html')

@app.route('/dashboard')
def dashboard():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    
    # Load unique zones for the dropdown
    zones = []
    data_path = os.path.join('data', 'zone_data.csv')
    if os.path.exists(data_path):
        import pandas as pd
        df = pd.read_csv(data_path)
        zones = sorted(df['zone'].unique().tolist())
        # ---- KPI calculations (simple, based on last vs previous year) ----
        kpis = {
            'total_zones': len(zones),
            'avg_pm25_change_pct': 0.0,
            'avg_population_growth_pct': 0.0,
            'avg_green_change_pct': 0.0
        }

        try:
            pm25_changes = []
            pop_changes = []
            green_changes = []

            # For each zone, look at the two most recent years (if available)
            for z in zones:
                z_hist = df[df['zone'] == z].sort_values('year')
                if len(z_hist) < 2:
                    continue
                last = z_hist.iloc[-1]
                prev = z_hist.iloc[-2]
                # percent change helpers (avoid division by zero)
                def pct_change(new, old):
                    try:
                        if float(old) == 0:
                            return 0.0
                        return ((float(new) - float(old)) / float(old)) * 100.0
                    except Exception:
                        return 0.0

                pm25_changes.append(pct_change(last.get('pm25', 0), prev.get('pm25', 0)))
                pop_changes.append(pct_change(last.get('population', 0), prev.get('population', 0)))
                green_changes.append(pct_change(last.get('green_area', 0), prev.get('green_area', 0)))

            if pm25_changes:
                kpis['avg_pm25_change_pct'] = round(sum(pm25_changes) / len(pm25_changes), 1)
            if pop_changes:
                kpis['avg_population_growth_pct'] = round(sum(pop_changes) / len(pop_changes), 1)
            if green_changes:
                kpis['avg_green_change_pct'] = round(sum(green_changes) / len(green_changes), 1)
        except Exception:
            # If anything goes wrong computing KPIs, leave defaults
            pass
        
    # Ensure kpis is defined even if data is missing
    if 'kpis' not in locals():
        kpis = {'total_zones': 0, 'avg_pm25_change_pct': 0.0, 'avg_population_growth_pct': 0.0, 'avg_green_change_pct': 0.0}

    # Build a list of available years from the dataset (past years). If dataset absent, leave empty.
    available_years = []
    try:
        import datetime
        current_year = datetime.datetime.now().year
        if os.path.exists(data_path):
            # df is defined above when data exists
            years = []
            try:
                years = sorted(df['year'].dropna().astype(int).unique().tolist())
            except Exception:
                years = []
            # Only include years up to current year (past/present)
            available_years = [y for y in years if y <= current_year]
            # sort descending so latest appears first in dropdown
            available_years = sorted(available_years, reverse=True)
            # provide future year options (next 30 years) for forecasting
            try:
                future_years = list(range(current_year + 1, current_year + 31))
            except Exception:
                future_years = []
    except Exception:
        available_years = []
        future_years = []

    return render_template('dashboard.html', username=session['username'], role=session['role'], zones=zones, kpis=kpis, available_years=available_years, future_years=future_years)

@app.route('/predict', methods=['POST'])
def predict():
    if 'user_id' not in session:
        return redirect(url_for('login'))
        
    zone = request.form['zone']
    year = int(request.form['year'])
    pred_type = request.form.get('pred_type', 'population')
    
    # Check if this is a request for full analysis
    if pred_type in ['analyze_smart_city', 'analyze_industry']:
        return analyze_feasibility_route(zone, year, pred_type)

    # ... (existing single prediction logic) ...
    # Load data needed for single prediction
    import pandas as pd
    import pickle
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    
    data_path = os.path.join('data', 'zone_data.csv')
    
    model_map = {
        'population': 'model_pop.pkl',
        'pm25': 'model_air.pkl',
        'water_pollution': 'model_water.pkl',
        'water_density': 'model_density.pkl',
        'green_area': 'model_green.pkl'
    }
    
    label_map = {
        'population': 'Population',
        'pm25': 'Air Pollution (PM2.5)',
        'water_pollution': 'Water Pollution Index',
        'water_density': 'Water Density (g/cm\u00b3)',
        'green_area': 'Green Cover Index'
    }
    
    model_file = model_map.get(pred_type, 'model_pop.pkl')
    model_path = os.path.join('model', model_file)
    target_label = label_map.get(pred_type, 'Population')
    
    if not os.path.exists(model_path):
        flash(f'Model for {target_label} not trained yet!')
        return redirect(url_for('dashboard'))
        
    df = pd.read_csv(data_path)
    zone_data = df[df['zone'] == zone].sort_values('year').iloc[-1]
    
    input_data = pd.DataFrame([{
        'lat': zone_data['lat'], 'lon': zone_data['lon'], 'year': year
    }])
    
    with open(model_path, 'rb') as f:
        model = pickle.load(f)
    
    prediction = model.predict(input_data)[0]

    # Log user activity: who made a prediction for which zone
    try:
        conn = get_db_connection()
        conn.execute('INSERT INTO activity_logs (user_id, username, action, zone) VALUES (?, ?, ?, ?)',
                     (session.get('user_id'), session.get('username'), 'predict', zone))
        conn.commit()
        conn.close()
    except Exception:
        # Non-fatal logging failure
        pass
    
    # Graph Generation (Legacy removed in favor of Chart.js, but keeping for backup or PDF if needed)
    # Prepare data for Chart.js
    zone_history = df[df['zone'] == zone].sort_values('year')
    col_map = {
        'population': 'population', 'pm25': 'pm25', 
        'water_pollution': 'water_pollution', 'water_density': 'water_density',
        'green_area': 'green_area'
    }
    y_col = col_map.get(pred_type, 'population')
    
    # Chart Data
    chart_years = zone_history['year'].tolist()
    chart_values = zone_history[y_col].tolist()
    
    # Append prediction
    chart_years.append(year)
    chart_values.append(float(prediction))
    
    chart_data = {
        'labels': chart_years,
        'values': chart_values,
        'metric_label': target_label
    }

    # Generate static image primarily for PDF download or fallback
    plt.figure(figsize=(10, 5))
    plt.plot(zone_history['year'], zone_history[y_col], marker='o', label='Historical')
    plt.plot(year, prediction, marker='x', color='red', markersize=10, label='Predicted')
    plt.title(f"{target_label} Forecast for {zone}")
    plt.xlabel('Year')
    plt.ylabel(target_label)
    plt.legend()
    plt.grid(True)
    graph_filename = f'graph_{pred_type}.png'
    graph_path = os.path.join('static', 'output', graph_filename)
    plt.savefig(graph_path)
    plt.close()
    
    # Compute a simple risk summary to show alongside the prediction
    try:
        latest_pm25 = float(zone_data.get('pm25', 0) or 0)
    except Exception:
        latest_pm25 = 0.0
    try:
        latest_pop = float(zone_data.get('population', 0) or 0)
    except Exception:
        latest_pop = 0.0
    try:
        latest_green = float(zone_data.get('green_area', 0) or 0)
    except Exception:
        latest_green = 0.0

    # Pollution risk categorization
    if latest_pm25 >= 60:
        pollution_risk = 'High'
    elif latest_pm25 >= 35:
        pollution_risk = 'Medium'
    else:
        pollution_risk = 'Low'

    # Population stress: compute percent change from previous year if available
    population_stress = 'Unknown'
    try:
        zhist = df[df['zone'] == zone].sort_values('year')
        if len(zhist) >= 2:
            prev = float(zhist.iloc[-2].get('population', 0) or 0)
            if prev and latest_pop is not None:
                pop_pct = ((latest_pop - prev) / prev) * 100.0
            else:
                pop_pct = 0.0
            if pop_pct >= 5:
                population_stress = 'High'
            elif pop_pct >= 1:
                population_stress = 'Medium'
            else:
                population_stress = 'Low'
        else:
            population_stress = 'Medium'
    except Exception:
        population_stress = 'Medium'

    # Green cover label
    if latest_green <= 20:
        green_cover_label = 'Low'
    elif latest_green <= 40:
        green_cover_label = 'Medium'
    else:
        green_cover_label = 'High'

    # Risk score heuristic (0-100)
    try:
        pm25_score = min(max((latest_pm25 / 100.0) * 60.0, 0.0), 60.0)
        pop_score = 0.0
        try:
            pop_score = min(max((pop_pct / 5.0) * 20.0, 0.0), 20.0)
        except Exception:
            pop_score = 6.0
        green_penalty = min(max((latest_green / 100.0) * 40.0, 0.0), 40.0)
        risk_score = int(max(0, min(100, 50 + pm25_score + pop_score - green_penalty)))
    except Exception:
        risk_score = 50

    return render_template('result.html', zone=zone, year=year, prediction=int(prediction) if pred_type=='population' else round(prediction, 2), 
                           mode='single', 
                           graph=graph_filename, label=target_label,
                           risk_score=risk_score, pollution_risk=pollution_risk,
                           population_stress=population_stress, green_cover=green_cover_label,
                           pm25=round(latest_pm25, 2), population=int(latest_pop), green_area=round(latest_green, 2),
                           chart_data=chart_data)


@app.route('/api/predict_all')
def api_predict_all():
    """Predict selected metric for all zones for a given year and return sorted list.

    Query params: metric (population|pm25|water_pollution|water_density|green_area), year (int)
    """
    if 'user_id' not in session:
        return jsonify({'error': 'authentication required'}), 401

    metric = request.args.get('metric', 'population')
    year = request.args.get('year', None)
    try:
        year = int(year) if year else None
    except Exception:
        return jsonify({'error': 'invalid year'}), 400

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return jsonify({'error': 'data not available'}), 500

    import pandas as pd
    import pickle

    df = pd.read_csv(data_path)
    if df.empty:
        return jsonify({'predictions': []})

    # prepare latest per zone (use latest available <= year if year provided)
    if year:
        df_f = df[df['year'] <= year]
        if df_f.empty:
            df_f = df
    else:
        df_f = df

    latest = df_f.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()

    model_map = {
        'population': os.path.join('model', 'model_pop.pkl'),
        'pm25': os.path.join('model', 'model_air.pkl'),
        'water_pollution': os.path.join('model', 'model_water.pkl'),
        'water_density': os.path.join('model', 'model_density.pkl'),
        'green_area': os.path.join('model', 'model_green.pkl')
    }

    model_path = model_map.get(metric)
    model = None
    if model_path and os.path.exists(model_path):
        try:
            with open(model_path, 'rb') as f:
                model = pickle.load(f)
        except Exception:
            model = None

    preds = []
    for _, r in latest.iterrows():
        z = r['zone']
        lat = r.get('lat'); lon = r.get('lon')
        val = None
        if model is not None and lat is not None and lon is not None and year is not None:
            try:
                inp = pd.DataFrame([{'lat': float(lat), 'lon': float(lon), 'year': int(year)}])
                pred = model.predict(inp)[0]
                val = float(pred)
            except Exception:
                val = None
        # fallback to historical value if no model or prediction failed
        if val is None:
            # use latest available value (from latest per zone)
            try:
                val = float(r.get(metric) or 0)
            except Exception:
                val = 0.0

        preds.append({'zone': z, 'value': int(val) if metric=='population' else round(float(val), 2)})

    # sort descending by value
    preds_sorted = sorted(preds, key=lambda x: x['value'], reverse=True)

    return jsonify({'metric': metric, 'year': year, 'predictions': preds_sorted})


@app.route('/api/population_estimate')
def api_population_estimate():
    """Return an estimated present population for the city by summing latest per-zone populations.

    Response JSON: { population: int, as_of_year: int }
    """
    if 'user_id' not in session:
        return jsonify({'error': 'authentication required'}), 401

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return jsonify({'error': 'data not available'}), 500

    try:
        import pandas as pd
        df = pd.read_csv(data_path)
        if df.empty:
            return jsonify({'population': 0, 'as_of_year': None})

        latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()
        # sum population
        pop_vals = latest['population'].fillna(0).astype(int).tolist()
        total_pop = int(sum(pop_vals))
        # find the max year present in latest rows (common as_of_year)
        try:
            as_of_year = int(latest['year'].max())
        except Exception:
            as_of_year = None

        return jsonify({'population': total_pop, 'as_of_year': as_of_year})
    except Exception:
        return jsonify({'error': 'failed to compute population estimate'}), 500


# --- Lightweight KPI poller (updates every minute by default) ---
KPI_CACHE_PATH = os.path.join('data', 'live_kpi_cache.json')
KPI_CACHE_LOCK = threading.Lock()
if 'KPI_CACHE' not in app.config:
    app.config['KPI_CACHE'] = {'samples': [], 'last_updated': None}


def compute_population_estimate():
    """Return (total_population, as_of_year) or (None, None) on failure."""
    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return None, None
    try:
        import pandas as pd
        df = pd.read_csv(data_path)
        if df.empty:
            return 0, None
        latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()
        total_pop = int(latest['population'].fillna(0).astype(int).sum())
        try:
            as_of_year = int(latest['year'].max())
        except Exception:
            as_of_year = None
        return total_pop, as_of_year
    except Exception:
        return None, None


def load_kpi_cache_from_disk():
    try:
        if os.path.exists(KPI_CACHE_PATH):
            with open(KPI_CACHE_PATH, 'r') as f:
                data = json.load(f)
                app.config['KPI_CACHE'] = data
    except Exception:
        # ignore load failures
        pass


def save_kpi_cache_to_disk():
    try:
        with KPI_CACHE_LOCK:
            _dir = os.path.dirname(KPI_CACHE_PATH)
            if _dir and not os.path.exists(_dir):
                os.makedirs(_dir, exist_ok=True)
            with open(KPI_CACHE_PATH, 'w') as f:
                json.dump(app.config['KPI_CACHE'], f)
    except Exception:
        pass


# --- Place image / description helper (Wikimedia) ---
PLACE_CACHE_PATH = os.path.join('data', 'place_image_cache.json')
PLACE_CACHE_LOCK = threading.Lock()

# --- Air quality cache (server-side proxy) ---
AIR_CACHE_PATH = os.path.join('data', 'air_cache.json')
AIR_CACHE_LOCK = threading.Lock()

def load_place_cache():
    try:
        if os.path.exists(PLACE_CACHE_PATH):
            with open(PLACE_CACHE_PATH, 'r') as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def save_place_cache(cache):
    try:
        with PLACE_CACHE_LOCK:
            _dir = os.path.dirname(PLACE_CACHE_PATH)
            if _dir and not os.path.exists(_dir):
                os.makedirs(_dir, exist_ok=True)
            with open(PLACE_CACHE_PATH, 'w') as f:
                json.dump(cache, f)
    except Exception:
        pass


def fetch_wikimedia_for_place(name, city=None, thumb_size=640):
    """Best-effort: search Wikipedia for `name` (optionally add city) and return
    dict with keys: image (thumbnail URL) and extract (short description). Results
    are suitable for presentation and are cached to disk.
    """
    if not name:
        return {}
    q = name
    if city and city.lower() not in name.lower():
        q = f"{name} {city}"

    cache = load_place_cache()
    key = q.strip().lower()
    if key in cache:
        return cache[key]

    result = {}
    try:
        # 1) search for a relevant page
        search_url = 'https://en.wikipedia.org/w/api.php'
        params = {
            'action': 'query', 'list': 'search', 'srsearch': q, 'format': 'json', 'srlimit': 1
        }
        r = requests.get(search_url, params=params, timeout=6)
        pageid = None
        if r.status_code == 200:
            j = r.json()
            hits = j.get('query', {}).get('search', [])
            if hits:
                pageid = hits[0].get('pageid')

        # 2) if page found, request thumbnail, extract and title
        if pageid:
            params2 = {
                'action': 'query', 'pageids': pageid, 'prop': 'pageimages|extracts',
                'exintro': 1, 'explaintext': 1, 'pithumbsize': thumb_size, 'format': 'json'
            }
            r2 = requests.get(search_url, params=params2, timeout=6)
            if r2.status_code == 200:
                j2 = r2.json()
                pages = j2.get('query', {}).get('pages', {})
                pg = pages.get(str(pageid)) or next(iter(pages.values()), {})
                thumb = pg.get('thumbnail', {}).get('source')
                extract = pg.get('extract')
                title = pg.get('title')
                if thumb:
                    result['image'] = thumb
                if extract:
                    # truncate to sensible length
                    result['extract'] = (extract[:900] + '...') if len(extract) > 900 else extract
                if title:
                    result['title'] = title
                    # safe wikipedia URL
                    result['page_url'] = f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"

    except Exception:
        # best-effort only
        result = {}

    # cache result (even if empty to avoid repeated failing lookups)
    try:
        cache[key] = result
        save_place_cache(cache)
    except Exception:
        pass

    return result


def load_air_cache():
    try:
        if os.path.exists(AIR_CACHE_PATH):
            with open(AIR_CACHE_PATH, 'r') as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def save_air_cache(cache):
    try:
        with AIR_CACHE_LOCK:
            _dir = os.path.dirname(AIR_CACHE_PATH)
            if _dir and not os.path.exists(_dir):
                os.makedirs(_dir, exist_ok=True)
            with open(AIR_CACHE_PATH, 'w') as f:
                json.dump(cache, f)
    except Exception:
        pass


def get_air_quality_from_open_meteo(lat, lon):
    """Try to fetch pm2_5, pm10, no2, o3, so2 from Open-Meteo. Return dict with keys or raise."""
    base = 'https://air-quality-api.open-meteo.com/v1/air-quality'
    params_full = {
        'latitude': lat,
        'longitude': lon,
        'hourly': 'pm2_5,pm10,no2,o3,so2'
    }
    try:
        r = requests.get(base, params=params_full, timeout=8)
        j = r.json()
        if j.get('error'):
            raise ValueError(j.get('reason') or 'open-meteo error')
        hourly = j.get('hourly', {})
        # ensure pm2_5 and pm10 at least present
        if not hourly or not (hourly.get('pm2_5') or hourly.get('pm10')):
            raise ValueError('missing pm arrays')
        # pick last available element
        out = {}
        for k in ['pm2_5','pm10','no2','o3','so2']:
            arr = hourly.get(k) or []
            out[k] = arr[-1] if arr else None
        out['generationtime_ms'] = j.get('generationtime_ms')
        out['latitude'] = j.get('latitude')
        out['longitude'] = j.get('longitude')
        # time of last sample if available
        times = hourly.get('time') or []
        out['time'] = times[-1] if times else None
        out['source'] = 'open-meteo-full'
        return out
    except Exception as e:
        # bubble up to caller for fallback
        raise


def get_air_quality_pm_only(lat, lon):
    base = 'https://air-quality-api.open-meteo.com/v1/air-quality'
    params = {'latitude': lat, 'longitude': lon, 'hourly': 'pm10,pm2_5'}
    try:
        r = requests.get(base, params=params, timeout=8)
        j = r.json()
        hourly = j.get('hourly', {})
        out = {}
        arr2 = hourly.get('pm2_5') or []
        arr10 = hourly.get('pm10') or []
        out['pm2_5'] = arr2[-1] if arr2 else None
        out['pm10'] = arr10[-1] if arr10 else None
        out['no2'] = None; out['o3'] = None; out['so2'] = None
        out['generationtime_ms'] = j.get('generationtime_ms')
        out['latitude'] = j.get('latitude')
        out['longitude'] = j.get('longitude')
        times = hourly.get('time') or []
        out['time'] = times[-1] if times else None
        out['source'] = 'open-meteo-pm-only'
        return out
    except Exception:
        raise


@app.route('/api/air_quality')
def api_air_quality():
    """Server-side proxy to Open-Meteo air-quality API with simple caching.

    Query params: lat, lon (defaults to Bangalore). Returns JSON: { pm2_5, pm10, no2, o3, so2, time, source }
    """
    try:
        lat = float(request.args.get('lat', 12.9716))
        lon = float(request.args.get('lon', 77.5946))
    except Exception:
        lat, lon = 12.9716, 77.5946

    key = f"{lat:.4f},{lon:.4f}"
    cache = load_air_cache()
    now = time.time()
    # cache entry structure: { key: { ts: float, data: {...} } }
    if cache and isinstance(cache, dict) and key in cache:
        ent = cache.get(key, {})
        if ent and (now - ent.get('ts', 0) < 600):
            return jsonify(ent.get('data', {}))

    # Not cached or expired: fetch
    data = None
    try:
        data = get_air_quality_from_open_meteo(lat, lon)
    except Exception:
        try:
            data = get_air_quality_pm_only(lat, lon)
        except Exception:
            data = {'pm2_5': None, 'pm10': None, 'no2': None, 'o3': None, 'so2': None, 'time': None, 'source': 'error'}

    # persist
    try:
        cache = cache or {}
        cache[key] = {'ts': now, 'data': data}
        save_air_cache(cache)
    except Exception:
        pass

    return jsonify(data)


def fetch_external_weather_and_time(lat=12.9716, lon=77.5946):
    """Return dict: temp (C)|weathercode|datetime (ISO)|local_time (human) - best-effort. """
    temp = None
    wc = None
    dt = None
    local_time = None
    pressure = None
    humidity = None
    wind_speed = None
    wind_dir = None
    try:
        weather_url = 'https://api.open-meteo.com/v1/forecast'
        params = {
            'latitude': lat,
            'longitude': lon,
            'current_weather': 'true',
            'hourly': 'relativehumidity_2m,surface_pressure',
            'timezone': 'Asia/Kolkata'
        }
        r = requests.get(weather_url, params=params, timeout=6)
        if r.status_code == 200:
            j = r.json()
            cw = j.get('current_weather', {})
            temp = cw.get('temperature')
            wc = cw.get('weathercode')
            wind_speed = cw.get('windspeed')
            wind_dir = cw.get('winddirection')
            # try to pick humidity and pressure from hourly arrays matching current time
            try:
                hourly = j.get('hourly', {})
                times = hourly.get('time', [])
                rh = hourly.get('relativehumidity_2m', [])
                sp = hourly.get('surface_pressure', [])
                cur_time = cw.get('time')
                if cur_time and times:
                    try:
                        idx = times.index(cur_time)
                        if idx is not None:
                            if idx < len(rh):
                                humidity = rh[idx]
                            if idx < len(sp):
                                pressure = sp[idx]
                    except ValueError:
                        # fallback: use last available
                        if rh:
                            humidity = rh[-1]
                        if sp:
                            pressure = sp[-1]
            except Exception:
                pass
    except Exception:
        temp = None
        wc = None
        pressure = None
        humidity = None
        wind_speed = None
        wind_dir = None

    try:
        r2 = requests.get('https://worldtimeapi.org/api/timezone/Asia/Kolkata', timeout=6)
        if r2.status_code == 200:
            j2 = r2.json()
            dt = j2.get('datetime')
            # human-friendly local time
            try:
                import datetime as _dt
                dt_obj = _dt.datetime.fromisoformat(dt)
                local_time = dt_obj.strftime('%Y-%m-%d %H:%M:%S %z')
            except Exception:
                local_time = dt
    except Exception:
        dt = None
        local_time = None

    return {
        'temp': temp,
        'weathercode': wc,
        'datetime': dt,
        'local_time': local_time,
        'pressure': pressure,
        'humidity': humidity,
        'wind_speed': wind_speed,
        'wind_dir': wind_dir
    }


def compute_traffic_level(dt_iso, temp, weathercode):
    """Heuristic traffic: returns 'Low'|'Medium'|'High'|'Unknown' based on local hour and weather."""
    try:
        if not dt_iso:
            return 'Unknown'
        try:
            import datetime as _dt
            dt_obj = _dt.datetime.fromisoformat(dt_iso)
            hour = dt_obj.hour
        except Exception:
            hour = None
    except Exception:
        hour = None

    traffic = 'Low'
    try:
        if hour is not None:
            if (7 <= hour <= 10) or (17 <= hour <= 20):
                traffic = 'High'
            elif 11 <= hour <= 16:
                traffic = 'Medium'
        # heavy rain codes bump traffic to High
        if weathercode and isinstance(weathercode, (int, float)) and 61 <= int(weathercode) <= 67:
            traffic = 'High'
    except Exception:
        pass
    return traffic


def poll_kpi_once():
    pop, pop_year = compute_population_estimate()
    ext = fetch_external_weather_and_time()
    temp = ext.get('temp')
    wc = ext.get('weathercode')
    dt = ext.get('datetime')
    local_time = ext.get('local_time')
    traffic = compute_traffic_level(dt, temp, wc)

    # include additional weather metrics when available
    sample = {
        'ts': time.time(), 'datetime': dt, 'local_time': local_time,
        'temp': temp, 'weathercode': wc, 'traffic': traffic,
        'population': pop, 'pop_year': pop_year,
        'pressure': ext.get('pressure'), 'humidity': ext.get('humidity'),
        'wind_speed': ext.get('wind_speed'), 'wind_dir': ext.get('wind_dir')
    }
    with KPI_CACHE_LOCK:
        s = app.config.get('KPI_CACHE', {}).get('samples', []) or []
        s.append(sample)
        if len(s) > 1440:  # keep up to 24 hours at 1-min cadence
            s = s[-1440:]
        app.config['KPI_CACHE']['samples'] = s
        app.config['KPI_CACHE']['last_updated'] = time.time()
    save_kpi_cache_to_disk()


def kpi_poller_loop(interval_seconds=60):
    load_kpi_cache_from_disk()
    while True:
        try:
            poll_kpi_once()
        except Exception:
            pass
        time.sleep(interval_seconds)


def start_kpi_poller(interval_seconds=60):
    t = threading.Thread(target=kpi_poller_loop, args=(interval_seconds,), daemon=True)
    t.start()


@app.route('/api/kpi_cache')
def api_kpi_cache():
    # public-ish endpoint for logged-in users
    if 'user_id' not in session:
        return jsonify({'error': 'authentication required'}), 401
    with KPI_CACHE_LOCK:
        return jsonify(app.config.get('KPI_CACHE', {'samples': [], 'last_updated': None}))


@app.route('/api/kpi_poll_now', methods=['POST'])
def api_kpi_poll_now():
    if 'user_id' not in session:
        return jsonify({'error': 'authentication required'}), 401
    try:
        poll_kpi_once()
        with KPI_CACHE_LOCK:
            return jsonify(app.config.get('KPI_CACHE', {'samples': [], 'last_updated': None}))
    except Exception:
        return jsonify({'error': 'poll failed'}), 500

    # support multi-year horizon param: horizon=<int>
    horizon = request.args.get('horizon', None)
    try:
        horizon = int(horizon) if horizon is not None else None
    except Exception:
        horizon = None

    model_map = {
        'population': os.path.join('model', 'model_pop.pkl'),
        'pm25': os.path.join('model', 'model_air.pkl'),
        'water_pollution': os.path.join('model', 'model_water.pkl'),
        'water_density': os.path.join('model', 'model_density.pkl'),
        'green_area': os.path.join('model', 'model_green.pkl')
    }

    model_path = model_map.get(metric)
    model = None
    if model_path and os.path.exists(model_path):
        try:
            with open(model_path, 'rb') as f:
                model = pickle.load(f)
        except Exception:
            model = None

    preds = []
    for _, r in latest.iterrows():
        z = r['zone']
        lat = r.get('lat'); lon = r.get('lon')

        # if horizon requested, build series
        if horizon and model is not None and lat is not None and lon is not None:
            try:
                last_year = int(r.get('year') or 0)
                series = []
                final_val = None
                for h in range(1, int(horizon) + 1):
                    ty = last_year + h
                    inp = pd.DataFrame([{'lat': float(lat), 'lon': float(lon), 'year': int(ty)}])
                    try:
                        v = float(model.predict(inp)[0])
                    except Exception:
                        v = float(r.get(metric) or 0)
                    series.append({'year': ty, 'value': int(v) if metric=='population' else round(v, 2)})
                    final_val = series[-1]['value']
                preds.append({'zone': z, 'series': series, 'final': final_val})
                continue
            except Exception:
                # fallback to single value below
                pass

        # single-year prediction (or fallback) path
        val = None
        if model is not None and lat is not None and lon is not None and year is not None:
            try:
                inp = pd.DataFrame([{'lat': float(lat), 'lon': float(lon), 'year': int(year)}])
                pred = model.predict(inp)[0]
                val = float(pred)
            except Exception:
                val = None

        if val is None:
            try:
                val = float(r.get(metric) or 0)
            except Exception:
                val = 0.0

        preds.append({'zone': z, 'value': int(val) if metric=='population' else round(float(val), 2)})

    # If horizon-based series were produced, return them (sort by final)
    if horizon:
        preds_with_final = [p for p in preds if 'final' in p or ('series' in p and p['series'])]
        # if some entries were plain single values, convert to final for sorting
        for p in preds:
            if 'final' not in p:
                if 'value' in p:
                    p['final'] = p['value']
                else:
                    p['final'] = 0
        preds_sorted = sorted(preds, key=lambda x: x.get('final', 0), reverse=True)
        return jsonify({'metric': metric, 'horizon': horizon, 'predictions': preds_sorted})

    # sort descending by value for single-year
    preds_sorted = sorted(preds, key=lambda x: x['value'], reverse=True)
    return jsonify({'metric': metric, 'year': year, 'predictions': preds_sorted})


@app.route('/predict_all_results')
def predict_all_results():
    """Render a full-page table of predictions for all zones.

    Query params: metric (required), year OR horizon (optional). If horizon is provided (int),
    the target year will be computed as latest_year + horizon for each zone.
    """
    if 'user_id' not in session:
        return redirect(url_for('login'))

    metric = request.args.get('metric', 'population')
    year = request.args.get('year', None)
    horizon = request.args.get('horizon', None)
    try:
        year = int(year) if year and not str(year).startswith('horizon:') else None
    except Exception:
        year = None

    try:
        horizon = int(horizon) if horizon else None
    except Exception:
        horizon = None

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        flash('Zone data not available.')
        return redirect(url_for('dashboard'))

    import pandas as pd
    import pickle

    df = pd.read_csv(data_path)
    if df.empty:
        flash('No zone data found.')
        return redirect(url_for('dashboard'))

    # For each zone pick latest row
    latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()

    # prepare models map
    model_map = {
        'population': os.path.join('model', 'model_pop.pkl'),
        'pm25': os.path.join('model', 'model_air.pkl'),
        'water_pollution': os.path.join('model', 'model_water.pkl'),
        'water_density': os.path.join('model', 'model_density.pkl'),
        'green_area': os.path.join('model', 'model_green.pkl')
    }

    model_path = model_map.get(metric)
    model = None
    if model_path and os.path.exists(model_path):
        try:
            with open(model_path, 'rb') as f:
                model = pickle.load(f)
        except Exception:
            model = None

    preds = []
    for _, r in latest.iterrows():
        z = r['zone']
        lat = r.get('lat'); lon = r.get('lon')

        # horizon -> build series per zone
        if horizon and model is not None and lat is not None and lon is not None:
            try:
                last_year = int(r.get('year') or 0)
                series = []
                final_val = None
                for h in range(1, int(horizon) + 1):
                    ty = last_year + h
                    inp = pd.DataFrame([{'lat': float(lat), 'lon': float(lon), 'year': int(ty)}])
                    try:
                        v = float(model.predict(inp)[0])
                    except Exception:
                        v = float(r.get(metric) or 0)
                    series.append({'year': ty, 'value': int(v) if metric=='population' else round(v, 2)})
                    final_val = series[-1]['value']
                preds.append({'zone': z, 'series': series, 'final': final_val})
                continue
            except Exception:
                pass

        # single target year or fallback
        target_year = None
        if year is not None:
            target_year = int(year)
        elif horizon is not None:
            try:
                target_year = int(r.get('year') or 0) + int(horizon)
            except Exception:
                target_year = None

        val = None
        if model is not None and lat is not None and lon is not None and target_year is not None:
            try:
                inp = pd.DataFrame([{'lat': float(lat), 'lon': float(lon), 'year': int(target_year)}])
                val = float(model.predict(inp)[0])
            except Exception:
                val = None

        if val is None:
            try:
                val = float(r.get(metric) or 0)
            except Exception:
                val = 0.0

        preds.append({'zone': z, 'value': int(val) if metric=='population' else round(float(val), 2)})

    # Render: if horizon produced series, pass them through; otherwise render single-value list
    if horizon:
        # ensure each entry has a 'final' for sorting and display
        for p in preds:
            if 'final' not in p:
                p['final'] = p.get('value', 0)
        preds_sorted = sorted(preds, key=lambda x: x.get('final', 0), reverse=True)
        display_year = f"+{horizon} years"
        return render_template('predict_all_results.html', metric=metric, year=display_year, predictions=preds_sorted)

    preds_sorted = sorted(preds, key=lambda x: x['value'], reverse=True)
    display_year = year if year else 'latest'
    return render_template('predict_all_results.html', metric=metric, year=display_year, predictions=preds_sorted)


@app.route('/weather_results')
def weather_results():
    """Render a monthly weather graph for the selected year.

    Query param: year (int)
    If a data file data/weather_monthly.csv exists with columns (year, month, value)
    it will be used. Otherwise a simple synthetic monthly series is generated.
    """
    if 'user_id' not in session:
        return redirect(url_for('login'))

    year = request.args.get('year', None)
    try:
        year = int(year) if year is not None else None
    except Exception:
        year = None

    months = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]
    values = []

    data_path = os.path.join('data', 'weather_monthly.csv')
    if os.path.exists(data_path):
        # Expect columns: year, month (1-12), value
        try:
            import pandas as pd
            dfw = pd.read_csv(data_path)
            if year is None:
                # choose latest year in file
                try:
                    year = int(dfw['year'].max())
                except Exception:
                    year = None

            if year is not None:
                row = dfw[dfw['year'] == year]
                # Build values for months 1..12 (fallback 0)
                for m in range(1,13):
                    v = None
                    try:
                        v = float(row[row['month'] == m]['value'].iloc[0])
                    except Exception:
                        v = 0.0
                    values.append(round(v, 2))
        except Exception:
            values = []

    # If values still empty, generate synthetic monthly values (e.g., temperature-like curve)
    if not values:
        import math, random
        base_year = 2020
        seed = (year or base_year)
        rnd = random.Random(seed)
        # sinusoidal season pattern + small year trend
        year_trend = ((year or base_year) - base_year) * 0.03
        for m in range(1,13):
            # month angle (peak mid-year for northern hemisphere)
            angle = ((m - 1) / 12.0) * 2 * math.pi
            base = 22 + 8 * math.sin(angle - math.pi/2)  # shifts so Jan lower
            noise = rnd.uniform(-1.5, 1.5)
            v = base + year_trend + noise
            values.append(round(v, 2))

    # Ensure year is defined for the title
    import datetime
    if year is None:
        year = datetime.datetime.now().year

    return render_template('weather_results.html', year=year, months=months, values=values)




def calculate_usi(metrics):
    # USI = (WaterDensity*0.3 + Green*0.25 + (100-Pol)*0.2 + (100-Air)*0.25)
    # Normalize inputs to 0-100 scale roughly
    w_den = min(metrics['water_density'] * 100, 100) # 1.0 -> 100
    green = min(metrics['green_area'], 100)
    w_pol = max(0, 100 - metrics['water_pollution']) # Lower is better
    air = max(0, 100 - metrics['pm25']) # Lower is better
    
    score = (w_den * 0.30) + (green * 0.25) + (w_pol * 0.20) + (air * 0.25)
    return round(score, 1)

def get_usi_category(score):
    if score >= 75: return "Highly Suitable (Safe)"
    if score >= 40: return "Moderately Suitable (Needs Planning)"
    return "Not Suitable (High Risk)"

def calculate_isi(metrics):
    # Industrial Suitability Index (ISI)
    # Higher water density and LOWER population (free space) preferred
    w_den = min(metrics['water_density'] * 100, 100)
    w_pol = max(0, 100 - metrics['water_pollution'])
    
    # Strictly penalize high population (Safety & Free Space check)
    # Target: Pop < 120k is ideal, > 170k is high risk
    pop_val = metrics.get('population', 150000)
    if pop_val > 180000:
        pop_safety = 0 # No industry in hyper-crowded areas
    else:
        # Logistic-like penalty: much higher as it approaches 180k
        pop_safety = max(0, 100 - ((pop_val / 180000) ** 3 * 100))
    
    score = (w_den * 0.40) + (w_pol * 0.20) + (pop_safety * 0.40)
    
    # Final Safety Cap: If pop is too high, sustainability is strictly low
    if pop_val > 160000:
        score = min(score, 40)
        
    return round(score, 1)

def calculate_growth_rate(current, future, years):
    if years == 0: return 0
    # CAGR formula: (Future/Current)^(1/n) - 1
    # Simple growth: (Future - Current) / Current * 100 (Total growth)
    rate = ((future - current) / current) * 100
    return round(rate, 1)

def analyze_feasibility_route(zone, year, mode):
    import pandas as pd
    import pickle
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    
    data_path = os.path.join('data', 'zone_data.csv')
    df = pd.read_csv(data_path)
    
    # Historical Data
    hist_data = df[df['zone'] == zone].sort_values('year')
    latest_hist = hist_data.iloc[-1]
    last_year = int(latest_hist['year'])
    
    # Input for prediction
    input_data = pd.DataFrame([{'lat': latest_hist['lat'], 'lon': latest_hist['lon'], 'year': year}])
    
    metrics = ['population', 'pm25', 'water_pollution', 'water_density', 'green_area']
    predictions = {}
    graphs = {}
    
    # Predict all metrics
    for metric in metrics:
        model_name = {
            'population': 'model_pop.pkl', 'pm25': 'model_air.pkl',
            'water_pollution': 'model_water.pkl', 'water_density': 'model_density.pkl',
            'green_area': 'model_green.pkl'
        }[metric]
        
        if os.path.exists(os.path.join('model', model_name)):
            with open(os.path.join('model', model_name), 'rb') as f:
                model = pickle.load(f)
            pred_val = model.predict(input_data)[0]
            predictions[metric] = pred_val
            
            # Generate mini-graph
            plt.figure(figsize=(6, 4))
            plt.plot(hist_data['year'], hist_data[metric], marker='o', label='Past')
            plt.plot(year, pred_val, marker='x', color='red', label='Future')
            plt.title(metric.replace('_', ' ').title())
            plt.grid(True)
            fname = f"analyze_{metric}.png"
            plt.savefig(os.path.join('static', 'output', fname))
            plt.close()
            graphs[metric] = fname
            
    # --- ADVANCED ANALYTICS ---
    
    # 1. Mode-Specific Calculation
    if mode == 'analyze_smart_city':
        main_score = calculate_usi(predictions)
        score_title = "Urban Suitability Index"
        usi_score = main_score # for template compatibility if needed
    else:
        main_score = calculate_isi(predictions)
        score_title = "Industrial Suitability Index"
        usi_score = main_score

    usi_cat = get_usi_category(main_score)
    
    # 2. Growth Insights
    growth_insights = []
    years_diff = year - last_year
    
    if years_diff > 0:
        pop_growth = calculate_growth_rate(latest_hist['population'], predictions['population'], years_diff)
        air_change = calculate_growth_rate(latest_hist['pm25'], predictions['pm25'], years_diff)
        growth_insights.append(f"Population growth: {pop_growth}% over {years_diff} years.")
        
        if pop_growth > 10:
            growth_insights.append("Rapid population expansion detected. Risk of congestion.")
        
        if air_change > 0:
            growth_insights.append(f"Air pollution projected to rise by {air_change}%.")
        else:
            growth_insights.append(f"Air quality improving by {abs(air_change)}%.")
            
    else:
        # If predicting for current year, look at recent history (last available vs 5 years ago)
        try:
            recent_hist = df[df['zone'] == zone].sort_values('year')
            if len(recent_hist) > 1:
                curr = recent_hist.iloc[-1]
                past = recent_hist.iloc[0] if len(recent_hist) < 5 else recent_hist.iloc[-5]
                p_diff = int(curr['year']) - int(past['year'])
                
                if p_diff > 0:
                    pg = calculate_growth_rate(past['population'], curr['population'], p_diff)
                    growth_insights.append(f"Historical population growth: {pg}% over the last {p_diff} years.")
        except Exception:
            pass

    # 3. Mode-Specific Recommendations (Logic remains same)
    if mode == 'analyze_smart_city':
        title = "Smart City Development Suitability"
        if main_score >= 75:
            verdict = "Highly Suitable"
        elif main_score >= 40:
            verdict = "Moderately Suitable"
        else:
            verdict = "Not Suitable"
        
        # --- Suggest Alternatives ---
        alternative_zones = []
        try:
            # Get unique zones excluding current
            all_zones = df['zone'].unique()
            candidates = []
            for z in all_zones:
                if z == zone: continue
                # Get latest data for candidate
                z_data = df[df['zone'] == z].iloc[-1]
                # Simple heuristic: Check if it has better stats than current predicted
                # We use latest historical data as proxy for simple recommendation
                # Score: Water*0.3 + Green*0.25 + (100-Pol)*0.2 + (100-Air)*0.25
                c_metrics = {
                    'water_density': z_data['water_density'],
                    'green_area': z_data['green_area'],
                    'water_pollution': z_data['water_pollution'],
                    'pm25': z_data['pm25']
                }
                c_score = calculate_usi(c_metrics)
                if c_score > main_score: # remove strict >60 filter as requested
                    candidates.append({'zone': z, 'score': round(c_score / 100, 2)})
            
            # Sort and take top 3
            candidates.sort(key=lambda x: x['score'], reverse=True)
            alternative_zones = candidates[:3]
        except Exception as e:
            print(f"Error finding alternatives: {e}")
            
        reasons = []
        # Population Logic
        pop = predictions['population']
        if pop < 120000:
            reasons.append("Low population density (Spacious).")
        elif pop <= 170000:
            reasons.append("Moderate population density.")
        else:
            reasons.append("High population density (Risk of congestion).")

        # Green Cover Logic
        ga = predictions['green_area']
        if ga > 40:
            reasons.append("Good green cover availability.")
        elif ga >= 20:
            reasons.append("Average green cover.")
        else:
            reasons.append("Critical lack of green spaces.")
        
        actions = []
        if predictions['water_density'] < 0.5: 
            actions.append("Implement smart rainwater harvesting.")
        if predictions['pm25'] > 60: 
            actions.append("Establish 'Clean Air Zones'.")
        if predictions['green_area'] < 25:
            actions.append("Expand urban canopy coverage.")
        if predictions['population'] > 180000:
            actions.append("Improve traffic flow.")
        
        actions.append("Deploy IoT sensors.")
        actions.append("Incentivize vertical development.")

    else: # Industrial
        title = "Industrial Construction Feasibility"
        if main_score >= 70:
            verdict = "Feasible"
        elif main_score >= 40:
            verdict = "Moderately Feasible"
        else:
            verdict = "High Risk"
            
        # --- Suggest Alternatives ---
        alternative_zones = []
        try:
            all_zones = df['zone'].unique()
            candidates = []
            for z in all_zones:
                if z == zone: continue
                z_data = df[df['zone'] == z].iloc[-1]
                c_metrics = {
                    'water_density': z_data['water_density'],
                    'water_pollution': z_data['water_pollution'],
                    'population': z_data['population']
                }
                c_score = calculate_isi(c_metrics)
                if c_score > main_score:
                    candidates.append({'zone': z, 'score': round(c_score / 100, 2)})
            
            candidates.sort(key=lambda x: x['score'], reverse=True)
            alternative_zones = candidates[:3]
        except Exception:
            pass
        reasons = []
        if predictions['population'] > 160000:
            reasons.append("High population density nearby (Major Safety Risk).")
        elif predictions['population'] > 120000:
            reasons.append("Moderate density; requires strict industrial buffer zones.")
        else:
            reasons.append("Low population density (Ideal free space for industry).")
            
        if predictions['water_density'] > 0.6: 
            reasons.append("Sufficient water resources for technical cooling.")
        
        actions = []
        actions.append("Establish industrial buffer zones.")
        actions.append("Implement disaster-mitigation plans.")
        actions.append("Setup water treatment for waste.")
        if predictions['population'] > 120000:
            actions.append("Mandate resident relocation plans.")

    # --- DATA FOR CHARTS ---
    # Prepare lists for Chart.js
    chart_data = {
        'years': hist_data['year'].tolist() + [year],
        'population': hist_data['population'].tolist() + [predictions['population']],
        'pm25': hist_data['pm25'].tolist() + [predictions['pm25']],
        'green_area': hist_data['green_area'].tolist() + [predictions['green_area']],
        'water_density': hist_data['water_density'].tolist() + [predictions['water_density']]
    }

    return render_template('analysis_result.html', 
                           zone=zone, year=year, 
                           predictions=predictions, 
                           metrics=metrics,
                           graphs=graphs,
                           verdict=verdict,
                           reasons=reasons,
                           usi_score=usi_score,
                           usi_cat=usi_cat,
                           growth_insights=growth_insights,
                           actions=actions,
                           mode_title=title,
                           chart_data=chart_data,
                           report_mode=mode,
                           alternative_zones=alternative_zones) # Pass chart data

@app.route('/view_map/<zone>')
def view_map(zone):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    import folium
    from folium.plugins import HeatMap
    import pandas as pd

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        flash('Zone data not available.')
        return redirect(url_for('dashboard'))

    df = pd.read_csv(data_path)
    if df.empty:
        flash('No zone data found.')
        return redirect(url_for('dashboard'))

    # If user requested all zones, center map on mean coordinates
    if str(zone).lower() == 'all':
        mean_lat = df['lat'].mean()
        mean_lon = df['lon'].mean()
        m = folium.Map(location=[mean_lat, mean_lon], zoom_start=11)
        map_suffix = 'all'
    else:
        # Case-insensitive matching for zone names
        subset = df[df['zone'].astype(str).str.lower() == str(zone).lower()]
        if subset.empty:
            flash(f'Zone "{zone}" not found in dataset.')
            return redirect(url_for('dashboard'))
        target_zone_data = subset.sort_values('year').iloc[-1]
        m = folium.Map(location=[target_zone_data['lat'], target_zone_data['lon']], zoom_start=13)
        map_suffix = str(zone).replace(' ', '_')

    # Add markers for ALL zones with color coding using latest data
    unique_zones = df['zone'].unique()
    for z in unique_zones:
        z_hist = df[df['zone'] == z].sort_values('year')
        if z_hist.empty:
            continue
        z_data = z_hist.iloc[-1]

        metrics = {
            'water_density': float(z_data.get('water_density', 0) or 0),
            'green_area': float(z_data.get('green_area', 0) or 0),
            'water_pollution': float(z_data.get('water_pollution', 100) or 100),
            'pm25': float(z_data.get('pm25', 100) or 100)
        }
        usi = calculate_usi(metrics)

        if usi >= 80:
            color = 'green'
            status = 'High Suitability'
        elif usi >= 60:
            color = 'orange'
            status = 'Moderate'
        else:
            color = 'red'
            status = 'High Risk'

        popup_html = f"<b>{z}</b><br>Pop: {int(z_data.get('population', 0))}<br>USI Score: {usi} ({status})"
        folium.Marker([
            z_data['lat'], z_data['lon']
        ], popup=popup_html, icon=folium.Icon(color=color, icon='info-sign')).add_to(m)

    # Heatmap (Population)
    heat_data = []
    for _, row in df.iterrows():
        try:
            heat_data.append([float(row['lat']), float(row['lon']), float(row.get('population', 0) or 0)])
        except Exception:
            continue
    if heat_data:
        HeatMap(heat_data).add_to(m)

    # Ensure maps dir exists and save
    maps_dir = os.path.join('static', 'maps')
    if not os.path.exists(maps_dir):
        os.makedirs(maps_dir)
    map_name = f'map_{map_suffix}.html'
    map_path = os.path.join(maps_dir, map_name)
    m.save(map_path)

    # Prepare display name for template
    display_zone = 'All Zones' if str(zone).lower() == 'all' else zone
    map_exists = os.path.exists(map_path)

    return render_template('map.html', map_file=map_name, zone=display_zone, map_exists=map_exists)


@app.route('/city/<city>')
def city_page(city):
    """Render a simple city overview page (e.g., Bangalore) with aggregated KPIs and top zones."""
    if 'user_id' not in session:
        return redirect(url_for('login'))

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        flash('Zone data not available.')
        return redirect(url_for('dashboard'))

    import pandas as pd
    df = pd.read_csv(data_path)
    if df.empty:
        flash('No zone data available.')
        return redirect(url_for('dashboard'))

    # latest per zone
    latest = df.sort_values(['zone','year']).groupby('zone', as_index=False).last()

    # Overall city KPIs
    try:
        total_pop = int(latest['population'].fillna(0).astype(int).sum())
    except Exception:
        total_pop = None
    try:
        avg_pm25 = round(float(latest['pm25'].dropna().mean()), 2)
    except Exception:
        avg_pm25 = None
    try:
        avg_green = round(float(latest['green_area'].dropna().mean()), 2)
    except Exception:
        avg_green = None

    # Top zones
    top_pop = latest.sort_values('population', ascending=False).head(10).to_dict(orient='records')
    top_pm25 = latest.sort_values('pm25', ascending=False).head(10).to_dict(orient='records')

    # Load city-specific places (for Bengaluru) if available
    places = []
    try:
        if city.lower() in ('bengaluru', 'bangalore'):
            places_path = os.path.join('data', 'bengaluru_places.json')
            if os.path.exists(places_path):
                with open(places_path, 'r') as pf:
                    import json as _json
                    places = _json.load(pf)
    except Exception:
        places = []

    # Enrich places: add slug, if a local static image isn't provided or the file is missing,
    # try to fetch a thumbnail and short description from Wikimedia (cached). Also
    # build a simple slug for each place so we can link to a detail page.
    try:
        for p in places:
            # Normalize keys and add slug
            name = p.get('name') or p.get('title') or ''
            slug = p.get('slug')
            if not slug:
                # simple slugification
                slug = name.strip().lower().replace(' ', '-').replace('/', '-')
                p['slug'] = slug

            # If a local image key exists and file is present, keep it
            img_file = p.get('image')
            if img_file:
                static_path = os.path.join('static', 'images', 'bengaluru', img_file)
                if os.path.exists(static_path):
                    # local image exists, no need to fetch
                    continue

            # Otherwise try Wikimedia
            wm = fetch_wikimedia_for_place(name, city)
            if wm.get('image'):
                p['image_url'] = wm.get('image')
            if wm.get('extract') and (not p.get('description') or len(str(p.get('description')).strip()) < 20):
                p['description'] = wm.get('extract')
            if wm.get('page_url'):
                p['wiki_url'] = wm.get('page_url')
            if wm.get('title') and not p.get('wiki_title'):
                p['wiki_title'] = wm.get('title')
    except Exception:
        # non-fatal - just continue without enrichment
        pass

    # Also fetch a city-level hero and introduction from Wikipedia for the page header
    city_wm = {}
    try:
        city_wm = fetch_wikimedia_for_place(city)
    except Exception:
        city_wm = {}

    # Provide a small map link that reuses view_map('all') or zone list
    return render_template('city.html', city=city, total_pop=total_pop, avg_pm25=avg_pm25, avg_green=avg_green, top_pop=top_pop, top_pm25=top_pm25, places=places, city_wm=city_wm)


@app.route('/api/map/zones')
def api_map_zones():
    """Return latest point metrics for all zones as JSON."""
    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return jsonify({'error': 'data not available'}), 500
    import pandas as pd
    df = pd.read_csv(data_path)
    if df.empty:
        return jsonify({'zones': []})

    latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()
    out = []
    for _, r in latest.iterrows():
        out.append({
            'zone': r['zone'],
            'lat': float(r.get('lat') or 0),
            'lon': float(r.get('lon') or 0),
            'population': int(r.get('population') or 0),
            'pm25': float(r.get('pm25') or 0),
            'green_area': float(r.get('green_area') or 0),
            'water_density': float(r.get('water_density') or 0)
        })
    return jsonify({'zones': out})


@app.route('/city/<city>/place/<slug>')
def place_detail(city, slug):
    """Render a detail view for a named place inside a city. Uses data/bengaluru_places.json."""
    if 'user_id' not in session:
        return redirect(url_for('login'))

    places = []
    places_path = os.path.join('data', 'bengaluru_places.json')
    if os.path.exists(places_path):
        try:
            with open(places_path, 'r') as pf:
                import json as _json
                places = _json.load(pf)
        except Exception:
            places = []

    # find matching slug
    sel = None
    for p in places:
        # ensure slug exists in file or compute ad-hoc
        if not p.get('slug'):
            name = p.get('name') or p.get('title') or ''
            p['slug'] = name.strip().lower().replace(' ', '-').replace('/', '-')
        if p.get('slug') == slug:
            sel = p
            break

    if not sel:
        flash('Place not found.')
        return redirect(url_for('city_page', city=city))

    # ensure enrichment (image_url/wiki_url) is present using fetcher if needed
    try:
        if not sel.get('image') and not sel.get('image_url'):
            wm = fetch_wikimedia_for_place(sel.get('name'), city)
            if wm.get('image'):
                sel['image_url'] = wm.get('image')
            if wm.get('extract') and (not sel.get('description') or len(str(sel.get('description')).strip()) < 20):
                sel['description'] = wm.get('extract')
            if wm.get('page_url'):
                sel['wiki_url'] = wm.get('page_url')
            if wm.get('title'):
                sel['wiki_title'] = wm.get('title')
    except Exception:
        pass

    return render_template('place_detail.html', city=city, place=sel)


@app.route('/api/map/boundaries')
def api_map_boundaries():
    """Serve a GeoJSON file containing zone boundaries if available.

    Expected location: data/boundaries.geojson (single file with features having a 'zone' property).
    """
    geo_path = os.path.join('data', 'boundaries.geojson')
    if not os.path.exists(geo_path):
        return jsonify({'error': 'boundaries not available'}), 404
    return send_file(geo_path, mimetype='application/geo+json')


@app.route('/api/map/predictions')
def api_map_predictions():
    """Return predicted metrics for all zones for a given year (if models exist).

    Query params: ?year=2025
    """
    year = request.args.get('year', None)
    try:
        import datetime
        year = int(year) if year else datetime.datetime.now().year
    except Exception:
        return jsonify({'error': 'invalid year'}), 400

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return jsonify({'error': 'data not available'}), 500

    import pandas as pd
    import pickle

    df = pd.read_csv(data_path)
    if df.empty:
        return jsonify({'predictions': []})

    latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()
    preds = []
    # load models if available
    pop_model = None
    pm_model = None
    pop_path = os.path.join('model', 'model_pop.pkl')
    pm_path = os.path.join('model', 'model_air.pkl')
    try:
        if os.path.exists(pop_path):
            with open(pop_path, 'rb') as f:
                pop_model = pickle.load(f)
    except Exception:
        pop_model = None
    try:
        if os.path.exists(pm_path):
            with open(pm_path, 'rb') as f:
                pm_model = pickle.load(f)
    except Exception:
        pm_model = None

    for _, r in latest.iterrows():
        node = {'zone': r['zone'], 'lat': float(r.get('lat') or 0), 'lon': float(r.get('lon') or 0)}
        inp = pd.DataFrame([{'lat': r.get('lat'), 'lon': r.get('lon'), 'year': int(year)}])
        try:
            node['pred_population'] = int(pop_model.predict(inp)[0]) if pop_model is not None else None
        except Exception:
            node['pred_population'] = None
        try:
            node['pred_pm25'] = float(pm_model.predict(inp)[0]) if pm_model is not None else None
        except Exception:
            node['pred_pm25'] = None
        preds.append(node)

    return jsonify({'predictions': preds, 'year': year})


@app.route('/api/map/nearby')
def api_map_nearby():
    """Return aggregated metrics for points within a radius (meters) around a lat/lon.

    Query params:
      lat (required), lon (required), radius (meters, default 1000), year (optional)
    """
    lat = request.args.get('lat', None)
    lon = request.args.get('lon', None)
    radius = float(request.args.get('radius', 1000))
    year = request.args.get('year', None)
    try:
        lat = float(lat); lon = float(lon)
    except Exception:
        return jsonify({'error': 'lat and lon required'}), 400

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return jsonify({'error': 'data not available'}), 500

    import pandas as pd
    import math

    df = pd.read_csv(data_path)
    if df.empty:
        return jsonify({'count': 0, 'zones': [], 'metrics': {}})

    # If year provided, restrict to rows with year <= requested (use latest per zone up to that year)
    if year:
        try:
            y = int(year)
            df = df[df['year'] <= y]
        except Exception:
            pass

    # for each zone, pick latest row (after any year filter)
    latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()

    def haversine_m(lat1, lon1, lat2, lon2):
        # returns distance in meters
        R = 6371000.0
        phi1 = math.radians(lat1); phi2 = math.radians(lat2)
        dphi = math.radians(lat2 - lat1); dl = math.radians(lon2 - lon1)
        a = math.sin(dphi/2.0)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(dl/2.0)**2
        return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))

    rows = []
    for _, r in latest.iterrows():
        try:
            rlat = float(r.get('lat') or 0); rlon = float(r.get('lon') or 0)
        except Exception:
            continue
        d = haversine_m(lat, lon, rlat, rlon)
        if d <= radius:
            rows.append((r, d))

    if not rows:
        return jsonify({'count': 0, 'zones': [], 'metrics': {}})

    # aggregate metrics
    zones = [r['zone'] for r,d in rows]
    total_population = sum(int(r.get('population') or 0) for r,d in rows)
    avg_pm25 = sum(float(r.get('pm25') or 0) for r,d in rows) / len(rows)
    avg_green = sum(float(r.get('green_area') or 0) for r,d in rows) / len(rows)
    avg_water_density = sum(float(r.get('water_density') or 0) for r,d in rows) / len(rows)

    return jsonify({
        'count': len(rows),
        'zones': zones,
        'metrics': {
            'total_population': int(total_population),
            'avg_pm25': round(avg_pm25,2),
            'avg_green_area_pct': round(avg_green,2),
            'avg_water_density': round(avg_water_density,3),
            'radius_m': radius
        }
    })


@app.route('/best_sites')
def best_sites():
    """Compute and show the best places for residential (home) and industrial construction.

    Uses latest available year per zone and the existing calculate_usi helper.
    """
    if 'user_id' not in session:
        return redirect(url_for('login'))

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        flash('Zone data not available.')
        return redirect(url_for('dashboard'))

    import pandas as pd

    df = pd.read_csv(data_path)
    if df.empty:
        flash('No zone data found.')
        return redirect(url_for('dashboard'))

    # Get latest row per zone
    latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()

    max_pop = max(latest['population'].max() or 1, 1)

    residential_candidates = []
    industrial_candidates = []

    for _, row in latest.iterrows():
        zone_name = row['zone']
        metrics = {
            'water_density': float(row.get('water_density', 0) or 0),
            'green_area': float(row.get('green_area', 0) or 0),
            'water_pollution': float(row.get('water_pollution', 100) or 100),
            'pm25': float(row.get('pm25', 100) or 100)
        }

        usi = calculate_usi(metrics)

        pop_norm = (float(row.get('population', 0) or 0) / max_pop) * 100

        # Residential score: prefer high USI, more green, lower population and lower PM2.5
        residential_score = usi + (metrics['green_area'] * 0.25) - (pop_norm * 0.25) - (metrics['pm25'] * 0.05)

        # Industrial score: Use specialized ISI helper for safety/free-space checks
        i_metrics = metrics.copy()
        i_metrics['population'] = float(row.get('population', 0) or 0)
        industrial_score = calculate_isi(i_metrics)

        residential_candidates.append({
            'zone': zone_name,
            'score': round(residential_score, 1),
            'usi': usi,
            'population': int(row.get('population', 0) or 0),
            'pm25': round(metrics['pm25'], 2),
            'green_area': round(metrics['green_area'], 2),
            'water_density': round(metrics['water_density'], 3)
        })

        industrial_candidates.append({
            'zone': zone_name,
            'score': round(industrial_score, 1),
            'usi': usi,
            'population': int(row.get('population', 0) or 0),
            'pm25': round(metrics['pm25'], 2),
            'green_area': round(metrics['green_area'], 2),
            'water_density': round(metrics['water_density'], 3)
        })

    # Sort and pick top 6
    residential_sorted = sorted(residential_candidates, key=lambda x: x['score'], reverse=True)[:6]
    industrial_sorted = sorted(industrial_candidates, key=lambda x: x['score'], reverse=True)[:6]

    # Allow filtering by mode via query param: analyze_smart_city or analyze_industry
    mode = request.args.get('mode', '')
    return render_template('best_sites.html', residential=residential_sorted, industrial=industrial_sorted, selected_mode=mode)


@app.route('/admin/zones', methods=['GET', 'POST'])
def admin_zones():
    if session.get('role') != 'admin':
        flash('Access denied. Admin only.')
        return redirect(url_for('dashboard'))

    import pandas as pd
    data_path = os.path.join('data', 'zone_data.csv')
    
    # Ensure data dir exists
    if not os.path.exists('data'):
        os.makedirs('data')
        
    # Load data
    df = pd.DataFrame()
    if os.path.exists(data_path):
        df = pd.read_csv(data_path)
    else:
        # Create empty if not exists
        df = pd.DataFrame(columns=['zone', 'year', 'population', 'pm25', 'water_pollution', 'water_density', 'green_area', 'lat', 'lon'])

    if request.method == 'POST':
        action = request.form.get('action')
        
        # Versioning
        versions_dir = os.path.join('data', 'versions')
        if not os.path.exists(versions_dir):
            os.makedirs(versions_dir)
        import shutil, time
        if os.path.exists(data_path):
            shutil.copy(data_path, os.path.join(versions_dir, f'zone_data_{int(time.time())}.csv'))

        if action == 'save_data':
            # Get form data
            zone = request.form.get('zone').strip()
            year = int(request.form.get('year'))
            
            # Fields
            row_data = {
                'zone': zone,
                'year': year,
                'population': int(request.form.get('population', 0)),
                'pm25': float(request.form.get('pm25', 0)),
                'water_pollution': float(request.form.get('water_pollution', 0)),
                'water_density': float(request.form.get('water_density', 0)),
                'green_area': float(request.form.get('green_area', 0)),
                # Preserve existing lat/lon if zone exists, else 0
                'lat': 0.0,
                'lon': 0.0
            }

            # Check for existing lat/lon from other rows of same zone
            existing_zone_rows = df[df['zone'] == zone]
            if not existing_zone_rows.empty:
                row_data['lat'] = existing_zone_rows.iloc[0].get('lat', 0)
                row_data['lon'] = existing_zone_rows.iloc[0].get('lon', 0)

            # Check identifying generic
            orig_zone = request.form.get('original_zone')
            orig_year = request.form.get('original_year')

            if orig_zone and orig_year:
                # Update existing
                mask = (df['zone'] == orig_zone) & (df['year'] == int(orig_year))
                # If we changed zone/year, we need to handle that carefully, 
                # but simplest is to just drop the old and append the new, or update in place if keys match.
                # Here we drop the old match and append new to handle key changes too.
                df = df[~mask]
                flash(f'Record updated for {zone} ({year}).')
            else:
                flash(f'New record added for {zone} ({year}).')
            
            # Append new/updated row
            # If there's already a row with new keys (and we didn't just delete it above), overwrite it
            df = df[~((df['zone'] == zone) & (df['year'] == year))]
            df = pd.concat([df, pd.DataFrame([row_data])], ignore_index=True)

        elif action == 'delete':
            zone = request.form.get('zone')
            year = int(request.form.get('year'))
            df = df[~((df['zone'] == zone) & (df['year'] == year))]
            flash(f'Record deleted: {zone} - {year}')

        # Save
        df = df.sort_values(by=['zone', 'year'])
        df.to_csv(data_path, index=False)
        return redirect(url_for('admin_zones'))

    # Prepare data for display
    search_zone = request.args.get('search_zone')
    search_year = request.args.get('search_year')

    all_data = []
    if not df.empty and search_zone:
        # Filter by zone
        filtered_df = df[df['zone'] == search_zone]
        
        # Filter by year if provided
        if search_year:
            try:
                 yr = int(search_year)
                 filtered_df = filtered_df[filtered_df['year'] == yr]
            except ValueError:
                pass
        
        all_data = filtered_df.sort_values(by=['year'], ascending=False).to_dict('records')
    
    unique_zones = sorted(df['zone'].unique().tolist()) if not df.empty else []
    
    return render_template('admin_zones.html', all_data=all_data, unique_zones=unique_zones, 
                           search_zone=search_zone, search_year=search_year)


@app.route('/submit_interest', methods=['POST'])
def submit_interest():
    """Endpoint to receive user interest submissions from the frontend form."""
    name = request.form.get('name')
    email = request.form.get('email')
    phone = request.form.get('phone')
    area = request.form.get('area')
    message = request.form.get('message', '')

    try:
        conn = get_db_connection()
        conn.execute('INSERT INTO user_interests (name, email, phone, area, message) VALUES (?, ?, ?, ?, ?)',
                     (name, email, phone, area, message))
        conn.commit()
        conn.close()
        flash('Thank you — your interest has been recorded. A broker will contact you if needed.')
    except Exception as e:
        flash(f'Failed to record your interest: {e}')

    return redirect(url_for('dashboard'))


@app.route('/admin/interests', methods=['GET', 'POST'])
def admin_interests():
    """Admin view to list and manage user interest submissions."""
    if session.get('role') != 'admin':
        flash('Access denied. Admin only.')
        return redirect(url_for('dashboard'))

    conn = get_db_connection()
    if request.method == 'POST':
        # handle delete action or bulk operations
        action = request.form.get('action')
        if action == 'delete':
            iid = request.form.get('id')
            try:
                conn.execute('DELETE FROM user_interests WHERE id = ?', (iid,))
                conn.commit()
                flash('Interest entry deleted.')
            except Exception as e:
                flash(f'Failed to delete entry: {e}')

    rows = conn.execute('SELECT * FROM user_interests ORDER BY timestamp DESC').fetchall()
    conn.close()
    return render_template('admin_interests.html', interests=rows)

@app.route('/admin/interests/download_pdf')
def download_interests_pdf():
    if session.get('role') != 'admin':
        flash('Access denied. Admin only.')
        return redirect(url_for('dashboard'))

    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM user_interests ORDER BY timestamp DESC').fetchall()
    conn.close()

    from fpdf import FPDF
    class InterestsPDF(FPDF):
        def header(self):
            self.set_font('Arial', 'B', 14)
            self.cell(0, 10, 'User Interests Report', 0, 1, 'C')
            self.ln(5)
            # Table Header
            self.set_font('Arial', 'B', 10)
            self.cell(10, 8, '#', 1)
            self.cell(40, 8, 'Name', 1)
            self.cell(50, 8, 'Email', 1)
            self.cell(30, 8, 'Phone', 1)
            self.cell(30, 8, 'Area', 1)
            self.cell(30, 8, 'Timestamp', 1)
            self.ln()

        def footer(self):
            self.set_y(-15)
            self.set_font('Arial', 'I', 8)
            self.cell(0, 10, f'Page {self.page_no()}', 0, 0, 'C')

    pdf = InterestsPDF()
    pdf.add_page()
    pdf.set_font('Arial', '', 9)

    for r in rows:
        pdf.cell(10, 8, str(r['id']), 1)
        pdf.cell(40, 8, str(r['name'])[:20], 1) # truncated
        pdf.cell(50, 8, str(r['email'])[:30], 1)
        pdf.cell(30, 8, str(r['phone'])[:15], 1)
        pdf.cell(30, 8, str(r['area'])[:15], 1)
        pdf.cell(30, 8, str(r['timestamp'])[:16], 1)
        pdf.ln()

    exports_dir = 'exports'
    if not os.path.exists(exports_dir):
        os.makedirs(exports_dir)
    
    filename = 'User_Interests_Report.pdf'
    filepath = os.path.join(exports_dir, filename)
    pdf.output(filepath)

    return send_file(filepath, as_attachment=True)





@app.route('/api/traffic')
def api_traffic():
    """Return a simple traffic score and recent population trend for a zone (JSON).

    Traffic score is a proxy computed from latest population and PM2.5.
    """
    zone = request.args.get('zone')
    if not zone:
        return jsonify({'error': 'zone parameter required'}), 400

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return jsonify({'error': 'data not available'}), 500

    import pandas as pd
    df = pd.read_csv(data_path)
    z_hist = df[df['zone'] == zone].sort_values('year')
    if z_hist.empty:
        return jsonify({'error': f'zone "{zone}" not found'}), 404

    latest = z_hist.iloc[-1]

    # Normalize population by max latest zone population to get 0-1
    latest_by_zone = df.sort_values('year').groupby('zone', as_index=False).last()
    max_pop = max(1, int(latest_by_zone['population'].max() or 1))
    pop_norm = float(latest.get('population', 0)) / max_pop

    # Normalize PM2.5 (assume 0-100 scale)
    pm25_val = float(latest.get('pm25', 0) or 0)
    pm25_norm = min(max(pm25_val / 100.0, 0.0), 1.0)

    # Recent population trend (last up to 6 entries)
    recent = z_hist.tail(6)
    recent_pop = [{'year': int(r['year']), 'population': int(r['population'])} for _, r in recent.iterrows()]

    # Compute recent growth percent relative to earliest in recent window
    growth_pct = 0.0
    if len(recent_pop) >= 2:
        first = recent_pop[0]['population']
        lastp = recent_pop[-1]['population']
        try:
            if first > 0:
                growth_pct = ((lastp - first) / first) * 100.0
        except Exception:
            growth_pct = 0.0

    # Normalize growth to 0-1 for positive growth only (cap at 50% -> 1.0)
    growth_score = 0.0
    if growth_pct > 0:
        growth_score = min(growth_pct / 50.0, 1.0)

    # Traffic score now blends population, pollution, and recent growth
    # weights: population 55%, pm25 25%, growth 20%
    traffic_score = round((pop_norm * 0.55 + pm25_norm * 0.25 + growth_score * 0.20) * 100, 1)

    if traffic_score >= 70:
        traffic_category = 'Heavy'
    elif traffic_score >= 40:
        traffic_category = 'Moderate'
    else:
        traffic_category = 'Light'

    return jsonify({
        'zone': zone,
        'traffic_score': traffic_score,
        'traffic_category': traffic_category,
        'pm25': pm25_val,
        'population': int(latest.get('population', 0) or 0),
        'recent_population': recent_pop,
        'growth_pct': round(growth_pct, 2)
    })


@app.route('/traffic/<zone>')
def traffic_page(zone):
    """Render a human-friendly traffic details page for a zone."""
    if 'user_id' not in session:
        return redirect(url_for('login'))

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        flash('Zone data not available.')
        return redirect(url_for('dashboard'))

    import pandas as pd

    df = pd.read_csv(data_path)
    z_hist = df[df['zone'] == zone].sort_values('year')
    if z_hist.empty:
        flash(f'Zone "{zone}" not found in dataset.')
        return redirect(url_for('dashboard'))

    latest = z_hist.iloc[-1]

    # Normalize population by max latest zone population to get 0-1
    latest_by_zone = df.sort_values('year').groupby('zone', as_index=False).last()
    max_pop = max(1, int(latest_by_zone['population'].max() or 1))
    pop_norm = float(latest.get('population', 0)) / max_pop

    pm25_val = float(latest.get('pm25', 0) or 0)
    pm25_norm = min(max(pm25_val / 100.0, 0.0), 1.0)

    recent = z_hist.tail(6)
    recent_pop = [{'year': int(r['year']), 'population': int(r['population'])} for _, r in recent.iterrows()]

    growth_pct = 0.0
    if len(recent_pop) >= 2:
        first = recent_pop[0]['population']
        lastp = recent_pop[-1]['population']
        try:
            if first > 0:
                growth_pct = ((lastp - first) / first) * 100.0
        except Exception:
            growth_pct = 0.0

    growth_score = 0.0
    if growth_pct > 0:
        growth_score = min(growth_pct / 50.0, 1.0)

    traffic_score = round((pop_norm * 0.55 + pm25_norm * 0.25 + growth_score * 0.20) * 100, 1)
    if traffic_score >= 70:
        traffic_category = 'Heavy'
    elif traffic_score >= 40:
        traffic_category = 'Moderate'
    else:
        traffic_category = 'Light'

    # Additional simulated analytics
    population = int(latest.get('population', 0) or 0)
    pm25 = pm25_val

    # previous snapshot (for simple delta calculations)
    prev_population = population
    prev_green = float(latest.get('green_area', 0) or 0)
    if len(z_hist) >= 2:
        prev_row = z_hist.iloc[-2]
        prev_population = int(prev_row.get('population', 0) or 0)
        prev_green = float(prev_row.get('green_area', 0) or prev_green)

    # Relative population density index (0-100) where 100 is the zone with max latest population
    population_density_index = round(pop_norm * 100, 1)

    # Built-up estimate = (100 - green_area %). Compute built-up growth over last period.
    built_prev = max(0.0, 100.0 - prev_green)
    built_now = max(0.0, 100.0 - float(latest.get('green_area', 0) or 0))
    built_up_growth_pct = 0.0
    try:
        if built_prev > 0:
            built_up_growth_pct = ((built_now - built_prev) / built_prev) * 100.0
    except Exception:
        built_up_growth_pct = 0.0

    # Congestion estimate (simulated): weights - population 60%, built-up growth 25%, pm25 15%
    built_factor = min(max(built_up_growth_pct / 50.0, 0.0), 1.0)
    congestion_index = round((pop_norm * 0.60 + built_factor * 0.25 + pm25_norm * 0.15) * 100, 1)

    # CO2 increase estimation (very rough): assume per-capita CO2 footprint (tons/year)
    per_capita_tons = 1.5  # tons CO2 per person per year (assumption)
    delta_pop = population - prev_population
    co2_increase_tons = round(max(delta_pop, 0) * per_capita_tons, 1)
    co2_base_tons = max(1, prev_population * per_capita_tons)
    co2_increase_pct = round((co2_increase_tons / co2_base_tons) * 100, 2) if co2_base_tons > 0 else 0.0

    # Simulated Monthly Traffic Data (12 points)
    # Simulate seasonal variation: higher in summer/monsoon, lower in winter, or random fluctuation around the score
    import random
    base_traffic = traffic_score
    monthly_traffic = []
    months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    
    for i in range(12):
        # Random variation +/- 10% plus some seasonality
        # Seasonality: peak in May/June (summer/pre-monsoon), dip in Dec/Jan
        season_factor = 1.0 + (0.1 if i in [4, 5] else -0.05 if i in [0, 11] else 0.0)
        val = base_traffic * season_factor * random.uniform(0.9, 1.1)
        monthly_traffic.append(min(max(int(val), 0), 100))

    # Render the template with the new simulated metrics
    return render_template('traffic.html', zone=zone, traffic_score=traffic_score, traffic_category=traffic_category,
                           growth_pct=round(growth_pct, 2), pm25=round(pm25, 1), population=population,
                           population_density_index=population_density_index,
                           built_up_growth_pct=round(built_up_growth_pct, 2), congestion_index=congestion_index,
                           co2_increase_tons=co2_increase_tons, co2_increase_pct=co2_increase_pct,
                           per_capita_tons=per_capita_tons,
                           monthly_traffic=monthly_traffic, months=months)


@app.route('/api/chat', methods=['POST'])
def api_chat():
    """Simple chatbot endpoint to answer dataset questions like highest pollution or safest zone.

    Expects form/json: { message: '...' }
    Returns JSON: { reply: '...' }
    """
    if 'user_id' not in session:
        return jsonify({'reply': 'Please login to use the assistant.'}), 401

    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        return jsonify({'reply': 'Zone dataset not available.'}), 500

    import pandas as pd
    import re

    df = pd.read_csv(data_path)

    # get message text from json or form
    payload = {}
    try:
        payload = request.get_json(force=False) or {}
    except Exception:
        payload = {}
    if not payload:
        payload = request.form.to_dict()

    message = payload.get('message') or payload.get('text') or ''
    txt = str(message).lower()

    # Helper: latest row per zone and list of zones
    latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last()
    zones_list = latest['zone'].tolist()

    # fuzzy zone matching using difflib to handle typos
    import difflib
    def find_zone_candidates(text, max_matches=3):
        # First look for direct substring matches
        direct = [z for z in zones_list if z and z.lower() in text]
        if direct:
            return direct
        # Otherwise, try fuzzy matching against whole text and individual words
        candidates = []
        words = re.findall(r"[a-zA-Z0-9]+", text)
        for w in words:
            m = difflib.get_close_matches(w, zones_list, n=max_matches, cutoff=0.7)
            for mm in m:
                if mm not in candidates:
                    candidates.append(mm)
        # Also try matching the full text
        m_full = difflib.get_close_matches(text, zones_list, n=max_matches, cutoff=0.6)
        for mm in m_full:
            if mm not in candidates:
                candidates.append(mm)
        return candidates

    # helper to detect integer N in query (e.g., top 3)
    def extract_number(text, default=None):
        m = re.search(r'(?:top\s*)(\d+)', text)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                return default
        m2 = re.search(r'\b(\d+)\b', text)
        if m2:
            try:
                return int(m2.group(1))
            except Exception:
                return default
        return default

    # metric keywords mapping -> dataframe column names
    METRIC_KEYS = {
        'pm25': ['pm25', 'pm2.5', 'air', 'pollut', 'air quality', 'air pollution'],
        'population': ['population', 'pop', 'people', 'residents'],
        'water_pollution': ['water pollution', 'waterpollution', 'water_pollution', 'water pol', 'water quality'],
        'water_density': ['water density', 'density', 'water_density'],
        'green_area': ['green', 'green area', 'greenery', 'green cover', 'trees']
    }

    def detect_metric(text):
        for key, kws in METRIC_KEYS.items():
            for kw in kws:
                if kw in text:
                    return key
        return None

    def zone_metrics_summary(row):
        return (f"{row['zone']}: Population {int(row.get('population',0))}, PM2.5 {round(float(row.get('pm25',0)),1)}, "
                f"WaterPoll {round(float(row.get('water_pollution',0)),1)}, WaterDensity {round(float(row.get('water_density',0)),2)}, GreenArea {round(float(row.get('green_area',0)),1)}")

    # Begin intent detection
    metric = detect_metric(txt)
    zone_candidates = find_zone_candidates(txt)
    top_n = extract_number(txt, default=None)

    # If user asks to list zones
    if 'list' in txt and 'zone' in txt:
        sample = ', '.join(zones_list[:12])
        return jsonify({'reply': f"Zones (sample): {sample}. Ask 'Show map for <zone>' or 'Compare <zone1> and <zone2>'."})

    # If metric requested
    if metric:
        col = metric
        # If zone mentioned, give zone-specific metric
        if zone_candidates:
            z = zone_candidates[0]
            row = latest[latest['zone'] == z].iloc[0]
            val = row.get(col, None)
            if pd.isna(val):
                return jsonify({'reply': f"No data for {col} in {z}."})
            if col == 'pm25':
                return jsonify({'reply': f"{z} — PM2.5: {round(float(val),1)}"})
            if col == 'population':
                return jsonify({'reply': f"{z} — Population: {int(val)}"})
            return jsonify({'reply': f"{z} — {col.replace('_',' ').title()}: {round(float(val),2)}"})
        # No zone: give top N by metric
        n = top_n or (5 if 'top' in txt or 'most' in txt else 3)
        sorted_df = latest.sort_values(col, ascending=(col!='pm25')) if col in latest.columns else latest
        top = sorted_df.head(n)
        items = []
        for _, r in top.iterrows():
            v = r.get(col, None)
            if pd.isna(v):
                continue
            items.append(f"{r['zone']} ({round(float(v),1)})")
        if not items:
            return jsonify({'reply': "No data available for that metric."})
        return jsonify({'reply': (f"Top {n} by {col}: " if n>1 else f"Top by {col}: ") + ', '.join(items)})

    # Safest/USI query (keep existing behaviour)
    if any(k in txt for k in ['safest', 'safe', 'suitable', 'usi', 'best site']):
        scores = []
        for _, r in latest.iterrows():
            metrics = {
                'water_density': float(r.get('water_density', 0) or 0),
                'green_area': float(r.get('green_area', 0) or 0),
                'water_pollution': float(r.get('water_pollution', 100) or 100),
                'pm25': float(r.get('pm25', 100) or 100)
            }
            usi = calculate_usi(metrics)
            scores.append({'zone': r['zone'], 'usi': usi})
        import pandas as _pd
        df_scores = _pd.DataFrame(scores).sort_values('usi', ascending=False)
        n = top_n or 1
        n = min(n, len(df_scores))
        top = df_scores.head(n)
        items = [f"{r['zone']} (USI {r['usi']})" for _, r in top.iterrows()]
        return jsonify({'reply': ("Top suitable zones: " if n>1 else "Safest / most suitable zone: ") + ", ".join(items)})

    # Compare two zones
    if 'compare' in txt or ' vs ' in txt or ' vs. ' in txt or ' than ' in txt:
        if len(zone_candidates) >= 2:
            a, b = zone_candidates[0], zone_candidates[1]
            ra = latest[latest['zone']==a].iloc[0]
            rb = latest[latest['zone']==b].iloc[0]
            def get_summary(r):
                metrics = {'water_density': float(r.get('water_density',0) or 0), 'green_area': float(r.get('green_area',0) or 0), 'water_pollution': float(r.get('water_pollution',0) or 0), 'pm25': float(r.get('pm25',0) or 0)}
                return calculate_usi(metrics), float(r.get('pm25',0) or 0), int(r.get('population',0) or 0)
            usi_a, pm_a, pop_a = get_summary(ra)
            usi_b, pm_b, pop_b = get_summary(rb)
            winner = a if usi_a > usi_b else b
            reply = (f"Comparison {a} vs {b}: {a} (USI {usi_a}, PM2.5 {pm_a}, Pop {pop_a}) — "
                     f"{b} (USI {usi_b}, PM2.5 {pm_b}, Pop {pop_b}). Better USI: {winner}.")
            return jsonify({'reply': reply})

    # If user mentioned a zone (fuzzy) and no metric, provide full zone summary
    if zone_candidates:
        z = zone_candidates[0]
        row = latest[latest['zone']==z].iloc[0]
        reply = zone_metrics_summary(row)
        # provide a helpful link to the map if available
        try:
            map_url = url_for('view_map', zone=z)
            reply += f" — Map: {map_url}"
        except Exception:
            pass
        return jsonify({'reply': reply})

    # small FAQ/help fallback
    if 'help' in txt or txt.strip() == '':
        return jsonify({'reply': "Try asking: 'Which zone has highest pollution?', 'Which zone is safest?', 'Compare Whitefield and Yelahanka', 'Top 3 by population', or 'List zones'."})

    # Generic fallback: attempt to give a short summary of dataset stats
    try:
        sample_zone = zones_list[0] if zones_list else None
        if sample_zone:
            s = latest[latest['zone'] == sample_zone].iloc[0]
            return jsonify({'reply': f"I couldn't parse that precisely. Example data: {zone_metrics_summary(s)}. Try asking about pollution, population or 'Top 3 by pm25'."})
    except Exception:
        pass

    return jsonify({'reply': "Sorry, I couldn't parse that. Try asking about pollution, safety, population, or comparing two zones."})

@app.route('/compare', methods=['GET'])
def compare_page():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    
    import pandas as pd
    data_path = os.path.join('data', 'zone_data.csv')
    df = pd.read_csv(data_path)
    zones = df['zone'].unique()
    return render_template('compare.html', zones=zones)


def _ensure_dir(path):
    if not os.path.exists(path):
        os.makedirs(path)


def generate_aggregated_report_pdf(year, filepath):
    """Generate a premium aggregated 'Urban Report' PDF for the given year."""
    import pandas as pd
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from fpdf import FPDF
    from datetime import datetime

    data_path = os.path.join('data', 'zone_data.csv')
    df = pd.read_csv(data_path) if os.path.exists(data_path) else pd.DataFrame()

    zones = sorted(df['zone'].dropna().unique().tolist()) if not df.empty else []
    total_zones = len(zones)
    latest = df.sort_values(['zone', 'year']).groupby('zone', as_index=False).last() if not df.empty else pd.DataFrame()

    _ensure_dir(os.path.join('static', 'output'))
    pop_chart = os.path.join('static', 'output', f'report_pop_{year}.png')
    pm_chart = os.path.join('static', 'output', f'report_pm25_{year}.png')

    if not latest.empty:
        # Styled charts
        plt.rcParams['font.family'] = 'sans-serif'
        
        # Pop Chart
        top_pop = latest.sort_values('population', ascending=False).head(8)
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.barh(top_pop['zone'][::-1], top_pop['population'][::-1], color='#4a7c59')
        ax.set_title(f'Demographic Distribution (Top 8 Zones)', fontsize=14, fontweight='bold', color='#2d3436')
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        plt.tight_layout()
        fig.savefig(pop_chart)
        plt.close(fig)

        # PM2.5 Chart
        top_pm = latest.sort_values('pm25', ascending=False).head(8)
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.barh(top_pm['zone'][::-1], top_pm['pm25'][::-1], color='#e17055')
        ax.set_title(f'Environmental Impact - PM2.5 (Top 8 Zones)', fontsize=14, fontweight='bold', color='#2d3436')
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        plt.tight_layout()
        fig.savefig(pm_chart)
        plt.close(fig)

    class PremiumPDF(FPDF):
        def header(self):
            self.set_fill_color(74, 124, 89) # Sage
            self.rect(0, 0, 210, 35, 'F')
            self.set_text_color(255, 255, 255)
            self.set_font('Arial', 'B', 22)
            self.cell(0, 20, 'UrbanForecast AI Executive Report', 0, 1, 'L')
            self.set_font('Arial', '', 9)
            self.set_y(22)
            self.cell(0, 5, f'Aggregated Intelligence Summary | Year: {year}', 0, 1, 'L')
            self.cell(0, 5, f'Generated on: {datetime.now().strftime("%d %b %Y, %H:%M")}', 0, 1, 'R')
            self.ln(12)

        def footer(self):
            self.set_y(-18)
            self.set_font('Arial', 'I', 8)
            self.set_text_color(120, 120, 120)
            self.cell(0, 10, f'Confidential Administrative Report - UrbanForecast AI | Page {self.page_no()}/{{nb}}', 0, 0, 'C')

    pdf = PremiumPDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    pdf.set_text_color(45, 52, 54)
    
    # KPI BOXES
    pdf.set_font('Arial', 'B', 14)
    pdf.cell(0, 10, 'KEY PERFORMANCE INDICATORS', 0, 1)
    
    pdf.set_fill_color(248, 249, 250)
    pdf.rect(10, 60, 60, 25, 'F')
    pdf.rect(75, 60, 60, 25, 'F')
    pdf.rect(140, 60, 60, 25, 'F')
    
    pdf.set_y(62)
    pdf.set_font('Arial', '', 9)
    pdf.set_x(12)
    pdf.cell(56, 5, 'TOTAL ZONES', 0, 0, 'C')
    pdf.set_x(77)
    pdf.cell(56, 5, 'AVG. PM2.5', 0, 0, 'C')
    pdf.set_x(142)
    pdf.cell(56, 5, 'POP. GROWTH %', 0, 1, 'C')
    
    pdf.set_font('Arial', 'B', 14)
    pdf.set_x(12); pdf.cell(56, 12, str(total_zones), 0, 0, 'C')
    
    avg_pm25 = round(latest['pm25'].mean(), 2) if not latest.empty else 0
    pdf.set_x(77); pdf.cell(56, 12, str(avg_pm25), 0, 0, 'C')
    
    pop_changes = []
    for z in zones:
        z_hist = df[df['zone'] == z].sort_values('year')
        if len(z_hist) >= 2:
            lastp, prevp = z_hist.iloc[-1]['population'], z_hist.iloc[-2]['population']
            if prevp != 0: pop_changes.append(((lastp - prevp) / prevp) * 100.0)
    avg_growth = round(sum(pop_changes)/len(pop_changes), 1) if pop_changes else 0.0
    
    pdf.set_x(142); pdf.cell(56, 12, f'{avg_growth}%', 0, 1, 'C')
    
    pdf.ln(12)
    
    # FINDINGS
    pdf.set_font('Arial', 'B', 13)
    pdf.cell(0, 10, 'PRIMARY ANALYTIC FINDINGS', 0, 1)
    pdf.set_font('Arial', '', 11)
    
    if not latest.empty:
        top5_pop = latest.sort_values('population', ascending=False).head(5)
        pdf.set_text_color(45, 52, 54) # Default dark
        pdf.multi_cell(0, 7, '> High Density Zones: ' + ', '.join([f"{r['zone']} ({int(r['population'])})" for _, r in top5_pop.iterrows()]))
        
        top5_pm = latest.sort_values('pm25', ascending=False).head(5)
        pdf.multi_cell(0, 7, '> High Pollution Zones (PM2.5): ' + ', '.join([f"{r['zone']} ({round(r['pm25'],1)})" for _, r in top5_pm.iterrows()]))

    pdf.ln(5)
    
    # CHARTS
    if os.path.exists(pop_chart):
        pdf.image(pop_chart, x=15, w=180)
        pdf.ln(95) # Move down past chart (approx 90mm height)
        
    if os.path.exists(pm_chart):
        pdf.image(pm_chart, x=15, w=180)
        pdf.ln(95) # Move down past chart

    pdf.ln(6)
    pdf.set_font('Arial', 'B', 12)
    pdf.cell(0, 8, 'STRATEGIC RECOMMENDATIONS', 0, 1)
    pdf.set_font('Arial', '', 11)
    
    pdf.multi_cell(0, 7, '> Prioritize air quality interventions in top PM2.5 zones.')
    pdf.multi_cell(0, 7, '> Invest in green cover expansion for high-density zones.')
    pdf.multi_cell(0, 7, '> Improve water resource planning where water density is low.')

    _ensure_dir(os.path.dirname(filepath))
    pdf.output(filepath)


def generate_forecast_report_pdf(year, filepath):
    """Generate a premium forecast PDF for the given year using available models."""
    import pandas as pd
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from fpdf import FPDF
    import pickle
    from datetime import datetime

    data_path = os.path.join('data', 'zone_data.csv')
    df = pd.read_csv(data_path) if os.path.exists(data_path) else pd.DataFrame()
    zones = sorted(df['zone'].dropna().unique().tolist()) if not df.empty else []

    preds = []
    metrics = ['population', 'pm25']
    model_map = {'population': 'model_pop.pkl', 'pm25': 'model_air.pkl'}

    for z in zones:
        z_hist = df[df['zone'] == z].sort_values('year')
        if z_hist.empty: continue
        latest = z_hist.iloc[-1]
        input_df = pd.DataFrame([{'lat': latest['lat'], 'lon': latest['lon'], 'year': year}])
        row = {'zone': z}
        for m in metrics:
            model_file = os.path.join('model', model_map[m])
            if os.path.exists(model_file):
                try:
                    with open(model_file, 'rb') as f:
                        model = pickle.load(f)
                    row[f'pred_{m}'] = float(model.predict(input_df)[0])
                except: row[f'pred_{m}'] = None
            else: row[f'pred_{m}'] = None
        preds.append(row)

    preds_df = pd.DataFrame(preds)

    _ensure_dir(os.path.join('static', 'output'))
    pop_chart = os.path.join('static', 'output', f'forecast_pop_{year}.png')
    pm_chart = os.path.join('static', 'output', f'forecast_pm25_{year}.png')

    if not preds_df.empty:
        plt.rcParams['font.family'] = 'sans-serif'
        if 'pred_population' in preds_df.columns and preds_df['pred_population'].notnull().any():
            top = preds_df.sort_values('pred_population', ascending=False).head(8)
            fig, ax = plt.subplots(figsize=(8,4))
            ax.barh(top['zone'][::-1], top['pred_population'][::-1], color='#4a7c59')
            ax.set_title(f'Projected Demographic Scale (Target Year: {year})', fontweight='bold')
            ax.spines['right'].set_visible(False); ax.spines['top'].set_visible(False)
            plt.tight_layout(); fig.savefig(pop_chart); plt.close(fig)
            
        if 'pred_pm25' in preds_df.columns and preds_df['pred_pm25'].notnull().any():
            top = preds_df.sort_values('pred_pm25', ascending=False).head(8)
            fig, ax = plt.subplots(figsize=(8,4))
            ax.barh(top['zone'][::-1], top['pred_pm25'][::-1], color='#e17055')
            ax.set_title(f'Projected Air Quality (Target Year: {year})', fontweight='bold')
            ax.spines['right'].set_visible(False); ax.spines['top'].set_visible(False)
            plt.tight_layout(); fig.savefig(pm_chart); plt.close(fig)

    class PremiumPDF(FPDF):
        def header(self):
            self.set_fill_color(74, 124, 89)
            self.rect(0, 0, 210, 35, 'F')
            self.set_text_color(255, 255, 255)
            self.set_font('Arial', 'B', 22)
            self.cell(0, 20, 'UrbanForecast AI Predictive Analysis', 0, 1, 'L')
            self.set_font('Arial', '', 9)
            self.set_y(22)
            self.cell(0, 5, f'Forecast Horizon: {year} | Predictive Intelligence Data', 0, 1, 'L')
            self.cell(0, 5, f'Generated on: {datetime.now().strftime("%d %b %Y, %H:%M")}', 0, 1, 'R')
            self.ln(12)

        def footer(self):
            self.set_y(-18); self.set_font('Arial', 'I', 8); self.set_text_color(120, 120, 120)
            self.cell(0, 10, f'Machine Learning Projection Report - UrbanForecast AI | Page {self.page_no()}/{{nb}}', 0, 0, 'C')

    pdf = PremiumPDF(); pdf.alias_nb_pages(); pdf.add_page(); pdf.set_font('Arial','',11)
    pdf.set_text_color(45, 52, 54)
    
    pdf.set_font('Arial', 'B', 14)
    pdf.cell(0, 10, f'STRATEGIC FORECAST FOR {year}', 0, 1)
    pdf.ln(2)

    if not preds_df.empty:
        if os.path.exists(pop_chart): pdf.image(pop_chart, x=15, w=180); pdf.ln(5)
        if os.path.exists(pm_chart): pdf.image(pm_chart, x=15, w=180); pdf.ln(10)

    pdf.set_font('Arial','B',13); pdf.cell(0,8,'EXECUTIVE PREDICTIVE SUMMARY',0,1)
    pdf.set_font('Arial','',11)
    if not preds_df.empty:
        if 'pred_pm25' in preds_df.columns:
            avg_pm = preds_df['pred_pm25'].dropna().mean() if not preds_df['pred_pm25'].dropna().empty else None
            if avg_pm is not None:
                pdf.set_text_color(74, 124, 89); pdf.cell(5, 7, '>', 0, 0); pdf.set_text_color(45, 52, 54)
                pdf.cell(0,7,f'Average projected PM2.5 level across monitored zones: {round(avg_pm,2)} ug/m3',0,1)
    
    pdf.ln(5)
    pdf.set_font('Arial', 'B', 12); pdf.cell(0, 8, 'STRATEGIC RECOMMENDATIONS', 0, 1); pdf.set_font('Arial', '', 11)
    pdf.set_text_color(74, 124, 89); pdf.cell(5, 7, '>', 0, 0); pdf.set_text_color(45, 52, 54)
    pdf.multi_cell(0,7,'Prioritize urban greening and emission mitigation in forecasted high-pollution sectors.')
    pdf.set_text_color(74, 124, 89); pdf.cell(5, 7, '>', 0, 0); pdf.set_text_color(45, 52, 54)
    pdf.multi_cell(0,7,'Validate AI-driven demographic projections with local survey data before infrastructure tenure.')

    _ensure_dir(os.path.dirname(filepath))
    pdf.output(filepath)


@app.route('/download_report/<report_type>/<int:year>')
def download_report(report_type, year):
    """Download predefined reports. report_type in ['urban','forecast']"""
    if session.get('role') != 'admin':
        flash('Access denied. Admin only.')
        return redirect(url_for('dashboard'))

    exports_dir = 'exports'
    _ensure_dir(exports_dir)
    if report_type == 'urban':
        filename = f'Urban_Report_{year}.pdf'
        filepath = os.path.join(exports_dir, filename)
        generate_aggregated_report_pdf(year, filepath)
        return send_file(filepath, as_attachment=True)
    elif report_type == 'forecast':
        filename = f'Forecast_Report_{year}.pdf'
        filepath = os.path.join(exports_dir, filename)
        generate_forecast_report_pdf(year, filepath)
        return send_file(filepath, as_attachment=True)
    else:
        flash('Unknown report type')
        return redirect(url_for('dashboard'))


@app.route('/download_analytics/<int:year>')
def download_analytics(year):
    """Export analytics as CSV or Excel. Query param: ?format=csv or xlsx (default xlsx)"""
    if session.get('role') != 'admin':
        flash('Access denied. Admin only.')
        return redirect(url_for('dashboard'))

    fmt = request.args.get('format', 'xlsx').lower()
    import pandas as pd
    data_path = os.path.join('data', 'zone_data.csv')
    if not os.path.exists(data_path):
        flash('Zone data not available.')
        return redirect(url_for('dashboard'))

    df = pd.read_csv(data_path)
    # For each zone, pick latest row up to the given year (if available)
    rows = []
    for z in df['zone'].dropna().unique():
        z_hist = df[(df['zone']==z) & (df['year'] <= year)].sort_values('year')
        if z_hist.empty:
            continue
        rows.append(z_hist.iloc[-1].to_dict())

    analytics_df = pd.DataFrame(rows)

    # Attempt to attach model predictions if models exist
    import pickle
    models = {
        'population': os.path.join('model', 'model_pop.pkl'),
        'pm25': os.path.join('model', 'model_air.pkl')
    }
    preds = {}
    for mname, mpath in models.items():
        if os.path.exists(mpath):
            try:
                with open(mpath, 'rb') as f:
                    model = pickle.load(f)
                # Build inputs
                inputs = analytics_df[['lat','lon']].copy()
                inputs['year'] = year
                vals = model.predict(inputs)
                analytics_df[f'pred_{mname}_{year}'] = vals
            except Exception:
                analytics_df[f'pred_{mname}_{year}'] = None

    exports_dir = 'exports'
    _ensure_dir(exports_dir)
    csv_path = os.path.join(exports_dir, f'analytics_{year}.csv')
    xlsx_path = os.path.join(exports_dir, f'analytics_{year}.xlsx')
    analytics_df.to_csv(csv_path, index=False)
    try:
        with pd.ExcelWriter(xlsx_path, engine='xlsxwriter') as writer:
            analytics_df.to_excel(writer, index=False, sheet_name='Analytics')
    except Exception:
        # fallback to to_excel default engine
        analytics_df.to_excel(xlsx_path, index=False)

    if fmt == 'csv':
        return send_file(csv_path, as_attachment=True)
    else:
        return send_file(xlsx_path, as_attachment=True)

@app.route('/compare_zones', methods=['POST'])
def compare_zones():
    import pandas as pd
    import pickle
    
    zone1 = request.form['zone1']
    zone2 = request.form['zone2']
    year = int(request.form['year'])
    mode = request.form['comp_mode']
    
    data_path = os.path.join('data', 'zone_data.csv')
    df = pd.read_csv(data_path)
    
    # Prepare inputs for both zones
    z1_row = df[df['zone'] == zone1].iloc[-1]
    z2_row = df[df['zone'] == zone2].iloc[-1]
    
    in1 = pd.DataFrame([{'lat': z1_row['lat'], 'lon': z1_row['lon'], 'year': year}])
    in2 = pd.DataFrame([{'lat': z2_row['lat'], 'lon': z2_row['lon'], 'year': year}])
    
    metrics = ['population', 'pm25', 'water_pollution', 'water_density', 'green_area']
    data1 = {}
    data2 = {}
    
    for metric in metrics:
         model_name = {
            'population': 'model_pop.pkl', 'pm25': 'model_air.pkl',
            'water_pollution': 'model_water.pkl', 'water_density': 'model_density.pkl',
            'green_area': 'model_green.pkl'
        }[metric]
         with open(os.path.join('model', model_name), 'rb') as f:
             m = pickle.load(f)
             data1[metric] = m.predict(in1)[0]
             data2[metric] = m.predict(in2)[0]
             
    # Calculate USI for both
    data1['usi'] = calculate_usi(data1)
    data2['usi'] = calculate_usi(data2)
    
    # Winner Logic
    winner = ""
    if mode == 'smart_city':
        # Winner has higher USI
        winner = zone1 if data1['usi'] > data2['usi'] else zone2
    else: # Industry
        # Winner has lower population density and usually lower pollution to start with
        # Simple logic: Better USI usually implies better infrastructure, but let's weigh population heaviler (safety)
        score1 = data1['usi'] - (data1['population']/10000) # Penalize high pop
        score2 = data2['usi'] - (data2['population']/10000)
        winner = zone1 if score1 > score2 else zone2
    
    mode_label = "Smart City" if mode == 'smart_city' else "Industrial Suitability"
    
    return render_template('comparison_result.html', 
                           zone1=zone1, data1=data1,
                           zone2=zone2, data2=data2,
                           year=year, winner=winner, mode_label=mode_label)

@app.route('/download/excel')
def download_excel():
    import pandas as pd
    data_path = os.path.join('data', 'zone_data.csv')
    if os.path.exists(data_path):
        # Just serve the CSV as the "dataset" for now to keep it simple and robust
        return send_file(data_path, as_attachment=True, download_name='zone_predictions.csv')
    return redirect(url_for('dashboard'))

@app.route('/download_sample')
def download_sample():
    data_path = os.path.join('data', 'zone_data.csv')
    if os.path.exists(data_path):
        return send_file(data_path, as_attachment=True, download_name='sample_zone_data.csv')
    else:
        flash("No dataset found.")
        return redirect(url_for('dashboard'))


@app.route('/download_pdf/<zone>/<int:year>/<mode>')
def download_pdf(zone, year, mode):
    """Generate and return a premium PDF report for a zone and year."""
    if 'user_id' not in session:
        return redirect(url_for('login'))

    import pandas as pd
    import pickle
    from datetime import datetime
    try:
        from fpdf import FPDF
    except Exception:
        flash('PDF generation dependency missing (fpdf).')
        return redirect(url_for('dashboard'))

    data_path = os.path.join('data', 'zone_data.csv')
    df = pd.read_csv(data_path) if os.path.exists(data_path) else pd.DataFrame()
    hist_data = df[df['zone'] == zone].sort_values('year')
    if hist_data.empty:
        flash(f'Zone "{zone}" not found.')
        return redirect(url_for('dashboard'))

    latest_hist = hist_data.iloc[-1]
    last_year = int(latest_hist['year'])
    input_data = pd.DataFrame([{'lat': latest_hist['lat'], 'lon': latest_hist['lon'], 'year': year}])

    # 1. Generate Predictions (Same logic as route)
    metrics_list = ['population', 'pm25', 'water_pollution', 'water_density', 'green_area']
    predictions = {}
    for m in metrics_list:
        model_name = {'population': 'model_pop.pkl', 'pm25': 'model_air.pkl',
                      'water_pollution': 'model_water.pkl', 'water_density': 'model_density.pkl',
                      'green_area': 'model_green.pkl'}[m]
        path = os.path.join('model', model_name)
        if os.path.exists(path):
            try:
                with open(path, 'rb') as f:
                    model = pickle.load(f)
                predictions[m] = float(model.predict(input_data)[0])
            except: predictions[m] = float(latest_hist.get(m, 0) or 0)
        else:
            predictions[m] = float(latest_hist.get(m, 0) or 0)

    # 2. Mode-Specific Scoring & Content
    if mode == 'analyze_smart_city':
        main_score = calculate_usi(predictions)
        score_title = "Urban Suitability Index (USI)"
        actions = []
        if predictions['water_density'] < 0.5: actions.append("Implement smart rainwater harvesting.")
        if predictions['pm25'] > 60: actions.append("Establish 'Clean Air Zones'.")
        if predictions['green_area'] < 25: actions.append("Expand urban canopy coverage.")
        actions.append("Deploy IoT sensors.")
        actions.append("Incentivize vertical development.")
    else:
        main_score = calculate_isi(predictions)
        score_title = "Industrial Suitability Index (ISI)"
        actions = [
            "Establish industrial buffer zones.",
            "Implement disaster-mitigation plans.",
            "Setup water treatment for waste."
        ]
        if predictions['population'] > 120000:
            actions.append("Mandate resident relocation plans.")

    usi_cat = get_usi_category(main_score)
    
    # 3. Build Premium PDF
    class PremiumPDF(FPDF):
        def header(self):
            # Header with Sage Green bar
            self.set_fill_color(74, 124, 89) # Sage Green
            self.rect(0, 0, 210, 40, 'F')
            self.set_text_color(255, 255, 255)
            self.set_font('Arial', 'B', 24)
            self.cell(0, 25, 'UrbanForecast AI Report', 0, 1, 'L')
            self.set_font('Arial', '', 10)
            self.set_y(22)
            self.cell(0, 10, f'ID: UF-ANL-{datetime.now().strftime("%Y%m%d")}-{zone[:3].upper()}', 0, 0, 'L')
            self.cell(0, 10, f'Generated on: {datetime.now().strftime("%d %b %Y, %H:%M")}', 0, 1, 'R')
            self.ln(15)

        def footer(self):
            self.set_y(-20)
            self.set_font('Arial', 'I', 8)
            self.set_text_color(100, 100, 100)
            self.cell(0, 10, 'This report is AI-generated based on historical trends. Page ' + str(self.page_no()) + '/{nb}', 0, 0, 'C')

    pdf = PremiumPDF()
    pdf.alias_nb_pages()
    pdf.add_page()
    
    # SECTION 1: EXECUTION SUMMARY
    pdf.set_text_color(45, 52, 54) # Soft Black
    pdf.set_font('Arial', 'B', 16)
    pdf.cell(0, 10, f'Analytic Summary for {zone} ({year})', 0, 1)
    pdf.ln(2)
    
    # Score Box
    pdf.set_fill_color(250, 249, 246) # Cream
    pdf.set_draw_color(74, 124, 89) # Sage
    pdf.rect(10, 55, 190, 35, 'FD')
    
    pdf.set_xy(15, 60)
    pdf.set_font('Arial', 'B', 12)
    pdf.cell(0, 10, score_title.upper(), 0, 1)
    
    pdf.set_font('Arial', 'B', 28)
    # Color based on score
    if main_score >= 75: pdf.set_text_color(16, 185, 129)
    elif main_score >= 40: pdf.set_text_color(245, 158, 11)
    else: pdf.set_text_color(231, 111, 81)
    
    pdf.set_xy(15, 70)
    pdf.cell(50, 15, f'{main_score}%', 0, 0)
    
    pdf.set_font('Arial', 'B', 14)
    pdf.set_xy(65, 72)
    pdf.cell(0, 10, usi_cat.upper(), 0, 1)
    
    pdf.ln(22)
    
    # SECTION 2: FORECAST METRICS
    pdf.set_text_color(45, 52, 54)
    pdf.set_font('Arial', 'B', 13)
    pdf.cell(0, 10, 'PROJECTED METRIC BREAKDOWN', 0, 1)
    
    # Table Header
    pdf.set_fill_color(74, 124, 89)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font('Arial', 'B', 11)
    pdf.cell(95, 10, ' Urban Indicator', 1, 0, 'L', True)
    pdf.cell(95, 10, ' Forecasted Value (Est.)', 1, 1, 'L', True)
    
    # Table Body
    pdf.set_text_color(45, 52, 54)
    pdf.set_font('Arial', '', 11)
    rows = [
        ('Population Density', f"{int(predictions['population']):,} residents"),
        ('Air Quality (PM2.5)', f"{round(predictions['pm25'], 2)} ug/m3"),
        ('Water Pollution Index', f"{round(predictions['water_pollution'], 2)} WPI"),
        ('Water Resource Density', f"{round(predictions['water_density'], 2)} Units"),
        ('Green Area Allocation', f"{round(predictions['green_area'], 2)}% Cover"),
    ]
    for label, val in rows:
        pdf.cell(95, 9, ' ' + label, 1, 0)
        pdf.cell(95, 9, ' ' + val, 1, 1)
    
    pdf.ln(10)
    
    # SECTION 3: STRATEGIC ACTION PLAN
    pdf.set_font('Arial', 'B', 13)
    pdf.cell(0, 10, 'STRATEGIC DEVELOPMENT ACTION PLAN', 0, 1)
    pdf.set_font('Arial', '', 11)
    
    for action in actions:
        pdf.set_font('Arial', 'B', 12)
        pdf.set_text_color(74, 124, 89)
        pdf.cell(5, 8, '>', 0, 0)
        pdf.set_font('Arial', '', 11)
        pdf.set_text_color(45, 52, 54)
        pdf.multi_cell(0, 8, action)
        pdf.ln(1)
        
    # SECTION 4: ALTERNATIVES
    # Recalculate top 3 alternatives for PDF
    try:
        all_zones = df['zone'].unique()
        candidates = []
        for z in all_zones:
            if z == zone: continue
            z_data = df[df['zone'] == z].iloc[-1]
            c_metrics = {k: z_data[k] for k in metrics_list}
            c_score = calculate_usi(c_metrics) if mode == 'analyze_smart_city' else calculate_isi(c_metrics)
            if c_score > main_score:
                candidates.append((z, c_score))
        candidates.sort(key=lambda x: x[1], reverse=True)
        top3 = candidates[:3]
        
        if top3:
            pdf.ln(5)
            pdf.set_font('Arial', 'B', 13)
            pdf.cell(0, 10, 'RECOMMENDED ALTERNATIVE ZONES', 0, 1)
            pdf.set_font('Arial', '', 11)
            alt_text = ", ".join([f"{z} ({round(s/100, 2)})" for z, s in top3])
            pdf.multi_cell(0, 8, f"For optimized project performance, consider shifting core development to: {alt_text}")
    except: pass

    exports_dir = 'exports'
    if not os.path.exists(exports_dir): os.makedirs(exports_dir)
    filename = f"Analytic_Report_{zone}_{year}.pdf"
    filepath = os.path.join(exports_dir, filename)
    pdf.output(filepath)

    return send_file(filepath, as_attachment=True)


# Placeholder for other routes to prevent template errors
@app.route('/upload', methods=['GET', 'POST'])
def upload_file():
    if session.get('role') != 'admin':
        flash('Access denied. Admin only.')
        return redirect(url_for('dashboard'))
    
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('No file part')
            return redirect(request.url)
        
        file = request.files['file']
        if file.filename == '':
            flash('No selected file')
            return redirect(request.url)
            
        if file and file.filename.endswith('.csv'):
            # Version the existing dataset first
            src = os.path.join(app.config['UPLOAD_FOLDER'], 'zone_data.csv')
            versions_dir = os.path.join(app.config['UPLOAD_FOLDER'], 'versions')
            if not os.path.exists(versions_dir):
                os.makedirs(versions_dir)
            if os.path.exists(src):
                import shutil, time
                ts = int(time.time())
                shutil.copy(src, os.path.join(versions_dir, f'zone_data_{ts}.csv'))

            filepath = os.path.join(app.config['UPLOAD_FOLDER'], 'zone_data.csv')
            file.save(filepath)
            flash('File uploaded successfully and previous version saved. Model needs retraining.')
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid file type. Please upload a CSV.')
            
    return render_template('upload.html')

if __name__ == '__main__':
    # Start KPI poller with 60s interval so dashboard has live data
    try:
        start_kpi_poller(interval_seconds=60)
    except Exception:
        pass
    app.run(debug=True, port=5000)
