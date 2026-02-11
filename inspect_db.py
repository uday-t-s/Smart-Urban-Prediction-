import sqlite3
import pandas as pd

def inspect_db():
    try:
        conn = sqlite3.connect('database.db')
        print("\n--- TABLES IN DATABASE.DB ---")
        tables = pd.read_sql("SELECT name FROM sqlite_master WHERE type='table';", conn)
        print(tables)
        
        print("\n--- CONTENT OF 'users' TABLE ---")
        users = pd.read_sql("SELECT id, username, role, password FROM users;", conn)
        print(users)
        
        conn.close()
    except Exception as e:
        print(f"Error reading database: {e}")

if __name__ == "__main__":
    inspect_db()
