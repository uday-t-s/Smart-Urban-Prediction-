from app import app

client = app.test_client()

with client.session_transaction() as sess:
    sess['user_id'] = 1
    sess['username'] = 'admin'
    sess['role'] = 'admin'

tests = [
    "Which zone has highest pollution?",
    "Which zone is safest?",
    "Top 3 most polluted zones",
    "Compare HSR Layout and Yelahanka",
    "What's the population of Whitefield?",
    "Show me top 5 by green area",
    "List zones",
    "Tell me about Yelahanka"
]

for q in tests:
    r = client.post('/api/chat', json={'message': q})
    print('Q:', q)
    try:
        print('Reply:', r.get_json())
    except Exception as e:
        print('Failed to parse response', e)
    print('-' * 60)
