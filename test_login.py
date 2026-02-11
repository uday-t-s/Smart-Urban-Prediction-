from werkzeug.security import check_password_hash, generate_password_hash
import sqlite3

def test_login(username, password):
    try:
        conn = sqlite3.connect('database.db')
        conn.row_factory = sqlite3.Row
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()
        
        if user:
            print(f"User found: {user['username']}")
            print(f"Stored Hash: {user['password']}")
            
            if check_password_hash(user['password'], password):
                print("SUCCESS: Password matches.")
            else:
                print("FAILURE: Password does NOT match.")
                # Debug: Generate what the hash should be roughly (salt differs but method is same)
                print(f"New Hash of input '{password}': {generate_password_hash(password)}")
        else:
            print("FAILURE: User not found.")
            
    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    print("Testing 'admin' / 'admin123'...")
    test_login('admin', 'admin123')
