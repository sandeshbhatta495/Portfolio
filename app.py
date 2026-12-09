# from flask import Flask, request, jsonify, send_file, render_template, url_for
# from flask_cors import CORS
# from flask_mail import Mail, Message
# import os
# from datetime import datetime
# from backend.database import Database

# app = Flask(__name__)
# CORS(app)

# # Configuration
# app.config['SECRET_KEY'] = 'your-secret-key-here-change-in-production'
# app.config['MAIL_SERVER'] = 'smtp.gmail.com'
# app.config['MAIL_PORT'] = 587
# app.config['MAIL_USE_TLS'] = True
# app.config['MAIL_USERNAME'] = os.getenv("MAIL_USERNAME")
# app.config['MAIL_PASSWORD'] = os.getenv("MAIL_PASSWORD")
# app.config['MAIL_DEFAULT_SENDER'] = os.getenv("MAIL_DEFAULT_SENDER")

# mail = Mail(app)
# db = Database()
import os
import re
import json
import requests
from datetime import datetime
from dotenv import load_dotenv
from flask import Flask, request, jsonify, send_file, render_template
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix
from backend.database import Database

load_dotenv()

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)  # real visitor IP on Render
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev-only-change-me')

origins = [o.strip() for o in os.getenv('CORS_ORIGINS', 'http://localhost:5000').split(',')]
CORS(app, resources={r"/api/*": {"origins": origins}})

limiter = Limiter(get_remote_address, app=app)
db = Database()

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
FIELD_LIMITS = {'name': 100, 'email': 120, 'subject': 150, 'message': 2000}


def send_email(name, email, subject, message):
    """Send mail through Resend's HTTPS API (SMTP is blocked on Render free)."""
    key = os.getenv('RESEND_API_KEY')
    to = os.getenv('RECIPIENT_EMAIL')
    if not key or not to:
        print('Email not configured')
        return False
    try:
        r = requests.post(
            'https://api.resend.com/emails',
            headers={'Authorization': f'Bearer {key}'},
            json={
                'from': os.getenv('MAIL_FROM', 'Portfolio <onboarding@resend.dev>'),
                'to': [to],
                'reply_to': email,
                'subject': f'Portfolio Contact: {subject}',
                'text': f'Name: {name}\nEmail: {email}\n\n{message}',
            },
            timeout=10,
        )
        if not r.ok:
            print(f'Resend error: {r.status_code}')
        return r.ok
    except requests.RequestException as e:
        print(f'Email failed: {e}')
        return False


@app.errorhandler(429)
def too_many(e):
    return jsonify({'error': 'Too many messages. Please try again later.'}), 429

@app.route('/')
def home():
    """Serve the main portfolio page"""
    return render_template('index.html')

@app.route('/api/contact', methods=['POST'])
@limiter.limit('5 per 15 minutes')
def contact():
    data = request.get_json(silent=True) or {}

    # Honeypot: real people never fill this hidden field
    if data.get('website'):
        return jsonify({'success': True}), 200

    clean = {}
    for field, max_len in FIELD_LIMITS.items():
        value = data.get(field)
        if not isinstance(value, str) or not value.strip():
            return jsonify({'error': f'Please fill in: {field}'}), 400
        value = value.strip()
        if len(value) > max_len:
            return jsonify({'error': f'{field} is too long (max {max_len})'}), 400
        clean[field] = value

    if not EMAIL_RE.match(clean['email']):
        return jsonify({'error': 'Please enter a valid email'}), 400

    db.save_contact(clean['name'], clean['email'], clean['subject'], clean['message'])

    if not send_email(clean['name'], clean['email'], clean['subject'], clean['message']):
        return jsonify({'error': 'Could not send your message. Please email me directly.'}), 502

    return jsonify({'success': True, 'message': 'Message sent successfully!'}), 200


@app.route('/api/download-resume', methods=['GET'])
def download_resume():
    """Handle resume download requests"""
    try:
        # Resume is now in static/assets
        BASE_DIR = os.path.dirname(os.path.abspath(__file__))
        resume_path = os.path.join(BASE_DIR, 'static', 'assets', 'Sandesh_Bhatta_Resume.pdf')
        
        if not os.path.exists(resume_path):
            return jsonify({'error': 'Resume file not found'}), 404
        
        # Track download
        db.track_resume_download()
        
        return send_file(
            resume_path,
            as_attachment=True,
            download_name='Sandesh_Bhatta_Resume.pdf',
            mimetype='application/pdf'
        )
        
    except Exception as e:
        print(f"Error in download-resume endpoint: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@app.route('/api/stats', methods=['GET'])
def get_stats():
    """Get portfolio statistics"""
    try:
        stats = db.get_stats()
        return jsonify(stats), 200
    except Exception as e:
        print(f"Error in stats endpoint: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@app.route('/api/projects', methods=['GET'])
def get_projects():
    """Get all projects by scanning the static/assets/projects directory and merging with metadata"""
    try:
        import json
        
        # Adjusted path to point to static/assets/projects
        projects_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'assets', 'projects')
        # projects_json_path = os.path.join(os.path.dirname(__file__), 'projects.json')
        projects_json_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backend', 'projects.json')
        
        if not os.path.exists(projects_dir):
            return jsonify({'error': 'Projects directory not found', 'path': projects_dir}), 404
        
        # Load project metadata from JSON
        project_metadata = {}
        if os.path.exists(projects_json_path):
            try:
                with open(projects_json_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    # Create a dictionary mapping filename to metadata
                    for proj in data.get('projects', []):
                        project_metadata[proj['filename']] = proj
            except Exception as e:
                print(f"Error loading projects.json: {e}")
        
        projects = []
        supported_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
        
        # Scan directory for image files
        for filename in os.listdir(projects_dir):
            file_path = os.path.join(projects_dir, filename)
            
            # Skip directories
            if os.path.isdir(file_path):
                # Check if it's a directory without extension (like 'n8n automation' or 'suduko solver')
                # Try to find an image inside or use the directory name
                if filename in project_metadata:
                    # Use metadata for this directory
                    metadata = project_metadata[filename]
                    project = {
                        'title': metadata.get('title', filename.replace('-', ' ').replace('_', ' ').title()),
                        'image': f'static/assets/projects/{filename}', 
                        'description': metadata.get('description', f'Project: {filename}'),
                        'tags': metadata.get('tags', []),
                        'category': metadata.get('category', 'all'),
                        'github': metadata.get('github', 'https://github.com/sandeshbhatta495')
                    }
                    projects.append(project)
                continue
            
            # Get file extension
            _, ext = os.path.splitext(filename)
            if ext.lower() not in supported_extensions:
                continue
            
            # Build path relative to web root (which is handled by Flask's static folder)
            # Since 'static' is the endpoint for static files, we construct the URL accordingly
            # Note: We return the path segment that the frontend will use. 
            # If frontend uses it directly in src, it should match the static route.
            # Assuming frontend will use it as src="static/assets/projects/filename"
            image_path = f'static/assets/projects/{filename}'
            
            # Check if we have metadata for this file
            if filename in project_metadata:
                metadata = project_metadata[filename]
                project = {
                    'title': metadata.get('title', os.path.splitext(filename)[0].replace('-', ' ').replace('_', ' ').title()),
                    'image': image_path,
                    'description': metadata.get('description', f'Project: {metadata.get("title", filename)}'),
                    'tags': metadata.get('tags', []),
                    'category': metadata.get('category', 'all'),
                    'github': metadata.get('github', 'https://github.com/sandeshbhatta495')
                }
            else:
                # Fallback to basic info if no metadata found
                title = os.path.splitext(filename)[0].replace('-', ' ').replace('_', ' ').title()
                project = {
                    'title': title,
                    'image': image_path,
                    'description': f'Project: {title}',
                    'tags': [],
                    'category': 'all',
                    'github': 'https://github.com/sandeshbhatta495'
                }
            
            projects.append(project)
        
        # Sort projects by title
        projects.sort(key=lambda x: x['title'])
        
        return jsonify(projects), 200
        
    except Exception as e:
        print(f"Error in projects endpoint: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@app.route('/health', methods=['GET'])
@limiter.exempt
def keep_alive_health():
    return 'OK', 200, {'Content-Type': 'text/plain; charset=utf-8'}


@app.route('/api/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'timestamp': datetime.now().isoformat()
    }), 200


if __name__ == '__main__':
    print("Starting Flask server...")
    print("Server running at http://localhost:5000")
    print("Press Ctrl+C to stop")
    app.run(debug=True, host='0.0.0.0', port=5000)