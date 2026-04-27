import fitz  # PyMuPDF
import sqlite3
import json
import os
import io
import re
from flask import Flask, request, jsonify, render_template_string, send_file
from PIL import Image
from google import genai
from google.genai import types  
from pydantic import BaseModel, Field

app = Flask(__name__)

# --- Configuration ---
WORKING_PDF_PATH = "working_smm.pdf"

# --- 1. Utility: Clean Table Names ---
def sanitize_table_name(name):
    clean_name = re.sub(r'\W+', '_', name.strip())
    if clean_name and clean_name[0].isdigit():
        clean_name = 'T_' + clean_name
    return clean_name

# --- 2. AI Setup ---
api_key = os.getenv("GEMINI_API_KEY", "AIzaSyCakzjbzrj2dmfMTYxuXpGnZq_x-Z7rLVI") 
client = genai.Client(api_key=api_key)

class SMMItem(BaseModel):
    item: str = Field(description="The core item/element being measured (e.g., 'Trench Excavation', 'Concrete Bed'). Keep it to 1-3 words. This is the DB Table Name.")
    clause: str = Field(description="The specific SMM clause reference.")
    particulars: str = Field(description="A SINGLE actionable measurement metric ONLY. Never group multiple metrics. If the source text says 'Kind, composition, mix', you MUST extract them as separate rules. Be ruthlessly succinct. If purely narrative, output exactly: 'No actionable measurement particulars'.")
    example: str = Field(description="MANDATORY: Generate realistic examples based ONLY on the single particular. If you provide more than one example, delimit them using a semicolon (;).")
    
class SMMSection(BaseModel):
    rules: list[SMMItem]

# --- 3. Backend Routes ---

HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>AutoQS-pro SMM Extractor</title>
    <style>
        body { font-family: Arial, sans-serif; margin: 0; padding: 0; display: flex; height: 100vh; overflow: hidden; }
        
        /* Upload Overlay */
        #upload-overlay {
            position: absolute; top: 0; left: 0; width: 100%; height: 100%;
            background: rgba(248, 249, 250, 0.98); z-index: 9999;
            display: flex; flex-direction: column; justify-content: center; align-items: center;
        }
        .upload-card {
            background: white; padding: 40px; border-radius: 8px; box-shadow: 0 4px 15px rgba(0,0,0,0.1);
            text-align: center; border: 1px solid #ddd;
        }
        .upload-card input[type="file"] { margin: 20px 0; font-size: 16px; }
        
        /* Main App Styles */
        #viewer-container { 
            flex: 7; overflow: auto; position: relative; background: #e0e0e0; 
            padding: 20px; text-align: center; scroll-behavior: smooth; 
        }
        #pdf-image { max-width: 100%; box-shadow: 0 4px 8px rgba(0,0,0,0.2); cursor: crosshair; display: block; margin: 0 auto;}
        #selection-box { position: absolute; border: 2px solid #007bff; background: rgba(0, 123, 255, 0.2); display: none; pointer-events: none; }
        #sidebar { flex: 3; background: #f8f9fa; padding: 20px; border-left: 1px solid #ccc; overflow-y: auto; }
        .form-group { margin-bottom: 10px; }
        label { display: block; font-weight: bold; margin-bottom: 3px; font-size: 14px;}
        input, textarea { width: 100%; padding: 6px; box-sizing: border-box; border: 1px solid #ccc; border-radius: 4px; font-size: 13px;}
        textarea { height: 60px; resize: vertical; }
        button { background: #28a745; color: white; border: none; padding: 10px 15px; cursor: pointer; border-radius: 4px; font-size: 16px; width: 100%; margin-top: 10px;}
        button:hover { background: #218838; }
        .btn-nav { background: #007bff; width: 40px; margin: 0; font-weight: bold; padding: 6px; font-size: 18px; }
        .btn-nav:hover { background: #0056b3; }
        #loading { display: none; color: #007bff; font-weight: bold; margin-bottom: 15px;}
        .nav-controls { margin-bottom: 15px; display: flex; gap: 5px; align-items: center; justify-content: flex-start;}
        .rule-block { background: white; padding: 15px; border: 1px solid #ddd; border-radius: 6px; margin-bottom: 15px; box-shadow: 0 2px 4px rgba(0,0,0,0.05); position: relative;}
        .delete-btn { position: absolute; top: 10px; right: 10px; background: #dc3545; padding: 4px 8px; font-size: 12px; width: auto; margin:0;}
        .delete-btn:hover { background: #c82333; }
        .table-badge { background: #17a2b8; color: white; padding: 3px 6px; border-radius: 3px; font-size: 11px; float: right;}
        #search-results a { color: #007bff; text-decoration: none; font-weight: bold; cursor: pointer; margin-right: 5px; }
        #search-results a:hover { text-decoration: underline; }
    </style>
</head>
<body>

    <div id="upload-overlay">
        <div class="upload-card">
            <h2>AutoQS-pro Initialization</h2>
            <p style="color: #555;">Upload your Standard Method of Measurement (SMM) PDF to begin.</p>
            <input type="file" id="pdf-upload" accept="application/pdf">
            <button onclick="submitPDF()" style="background: #007bff;">Load Document</button>
            <div id="upload-status" style="margin-top: 15px; font-weight: bold; color: #28a745;"></div>
        </div>
    </div>

    <div id="viewer-container">
        <div style="display: inline-block; position: relative; text-align: left;">
            <img id="pdf-image" draggable="false">
            <div id="selection-box"></div>
        </div>
    </div>

    <div id="sidebar">
        <h2>AutoQS-pro Extractor</h2>
        
        <div class="form-group" style="margin-bottom: 20px; border-bottom: 1px solid #ccc; padding-bottom: 15px;">
            <label>Search Document</label>
            <div style="display: flex; gap: 5px;">
                <input type="text" id="search-term" placeholder="e.g. Concrete, Trench">
                <button onclick="searchPDF()" style="background:#17a2b8; width: auto; margin: 0; padding: 6px 12px; font-size: 14px;">Search</button>
            </div>
            <div id="search-results" style="font-size: 13px; margin-top: 8px;"></div>
        </div>

        <label>Page Navigation</label>
        <div class="nav-controls">
            <button class="btn-nav" onclick="changePage(-1)">-</button>
            <input type="number" id="page-input" value="1" min="1" onchange="loadPage()" style="width: 70px; text-align: center; margin: 0; font-size: 16px; height: 34px;">
            <button class="btn-nav" onclick="changePage(1)">+</button>
            <span id="page-indicator" style="margin-left: 10px; font-size: 14px; font-weight: bold; color: #555;">Page 1</span>
        </div>
        
        <div class="form-group" style="margin-bottom: 20px;">
            <label>Current Section Context</label>
            <input type="text" id="section" value="Section F - Concrete Work" style="background:#e9ecef;">
        </div>

        <p style="font-size: 14px; color: #555;"><i>Draw a box over a table block. The 'Item' will become the Database Table Name.</i></p>
        <div id="loading">AI is analyzing and drafting examples...</div>
        
        <div id="rules-container"></div>

        <button onclick="logToDB()" id="log-btn" style="display:none;">Log All Records to Database</button>
    </div>

    <script>
        const img = document.getElementById('pdf-image');
        const box = document.getElementById('selection-box');
        const viewerContainer = document.getElementById('viewer-container');
        let startX, startY, isDrawing = false;

        function submitPDF() {
            const fileInput = document.getElementById('pdf-upload');
            const statusDiv = document.getElementById('upload-status');
            
            if(fileInput.files.length === 0) {
                alert("Please select a PDF file first.");
                return;
            }

            statusDiv.innerText = "Uploading & processing...";
            
            const formData = new FormData();
            formData.append('file', fileInput.files[0]);

            fetch('/upload_pdf', {
                method: 'POST',
                body: formData
            })
            .then(res => res.json())
            .then(data => {
                if(data.error) {
                    alert("Error: " + data.error);
                    statusDiv.innerText = "";
                } else {
                    document.getElementById('upload-overlay').style.display = 'none';
                    loadPage(); // Triggers page 1 load now that file is on server
                }
            })
            .catch(err => {
                alert('Upload failed.');
                statusDiv.innerText = "";
            });
        }

        function changePage(delta) {
            const input = document.getElementById('page-input');
            let newPage = parseInt(input.value) + delta;
            if (newPage < 1) newPage = 1;
            input.value = newPage;
            loadPage();
        }

        function loadPage() {
            const pageNum = document.getElementById('page-input').value;
            img.src = `/render_page/${pageNum}`;
            document.getElementById('page-indicator').innerText = `Page ${pageNum}`;
            document.getElementById('rules-container').innerHTML = '';
            document.getElementById('log-btn').style.display = 'none';
            viewerContainer.scrollTo(0,0);
        }

        function searchPDF() {
            const term = document.getElementById('search-term').value;
            const resDiv = document.getElementById('search-results');
            if(!term) return;
            
            resDiv.innerHTML = "<span style='color:#555;'>Searching...</span>";
            
            fetch('/search_pdf', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ query: term })
            })
            .then(res => res.json())
            .then(data => {
                if(data.error) {
                    resDiv.innerHTML = `<span style="color:red">Error: ${data.error}</span>`;
                } else if(data.pages.length === 0) {
                    resDiv.innerHTML = "<span style='color:red;'>No matches found in document.</span>";
                } else {
                    let links = data.pages.map(p => `<a onclick="document.getElementById('page-input').value=${p}; loadPage();">Pg ${p}</a>`).join(' | ');
                    resDiv.innerHTML = `Found on: ${links}`;
                }
            })
            .catch(err => {
                resDiv.innerHTML = "<span style='color:red;'>Search failed.</span>";
            });
        }

        img.addEventListener('mousedown', (e) => {
            isDrawing = true;
            const rect = img.getBoundingClientRect();
            startX = e.clientX - rect.left;
            startY = e.clientY - rect.top;
            
            box.style.left = startX + 'px';
            box.style.top = startY + 'px';
            box.style.width = '0px';
            box.style.height = '0px';
            box.style.display = 'block';
        });

        img.addEventListener('mousemove', (e) => {
            if (!isDrawing) return;
            const rect = img.getBoundingClientRect();
            const currentX = e.clientX - rect.left;
            const currentY = e.clientY - rect.top;

            box.style.width = Math.abs(currentX - startX) + 'px';
            box.style.height = Math.abs(currentY - startY) + 'px';
            box.style.left = Math.min(startX, currentX) + 'px';
            box.style.top = Math.min(startY, currentY) + 'px';
        });

        img.addEventListener('mouseup', (e) => {
            isDrawing = false;
            
            const rect = img.getBoundingClientRect();
            const ratioX = img.naturalWidth / rect.width;
            const ratioY = img.naturalHeight / rect.height;

            const extractData = {
                page: document.getElementById('page-input').value,
                section: document.getElementById('section').value,
                x: parseInt(box.style.left, 10) * ratioX,
                y: parseInt(box.style.top, 10) * ratioY,
                width: parseInt(box.style.width, 10) * ratioX,
                height: parseInt(box.style.height, 10) * ratioY
            };

            if (extractData.width > 20 && extractData.height > 20) {
                document.getElementById('loading').style.display = 'block';
                document.getElementById('log-btn').style.display = 'none';
                
                fetch('/extract_visual', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(extractData)
                })
                .then(res => res.json())
                .then(data => {
                    document.getElementById('loading').style.display = 'none';
                    if(data.error) {
                        alert("Error: " + data.error);
                        return;
                    }
                    
                    if(data.rules.length === 0) {
                        alert("No actionable measurement particulars were found in this block.");
                    } else {
                        renderRules(data.rules);
                    }
                })
                .catch(err => {
                    document.getElementById('loading').style.display = 'none';
                    alert('Extraction failed. Check the server terminal.');
                });
            }
        });

        function renderRules(rules) {
            const container = document.getElementById('rules-container');
            container.innerHTML = ''; 

            if(rules.length > 0) {
                document.getElementById('log-btn').style.display = 'block';
            }

            rules.forEach((rule, index) => {
                const blockHtml = `
                    <div class="rule-block" id="rule-${index}">
                        <button class="delete-btn" onclick="this.parentElement.remove()">X</button>
                        <span class="table-badge">DB Table: ${rule.item.replace(/\W+/g, '_')}</span>
                        <div class="form-group">
                            <label>Item (Table Name)</label>
                            <input type="text" class="r-item" value="${rule.item || ''}">
                        </div>
                        <div class="form-group">
                            <label>Clause</label>
                            <input type="text" class="r-clause" value="${rule.clause || ''}">
                        </div>
                        <div class="form-group">
                            <label>Particulars</label>
                            <textarea class="r-particulars">${rule.particulars || ''}</textarea>
                        </div>
                        <div class="form-group">
                            <label>Example</label>
                            <textarea class="r-example">${rule.example || ''}</textarea>
                        </div>
                    </div>
                `;
                container.innerHTML += blockHtml;
            });
        }

        function logToDB() {
            const section = document.getElementById('section').value;
            const blocks = document.querySelectorAll('.rule-block');
            const payloads = [];

            blocks.forEach(block => {
                payloads.push({
                    section: section,
                    item: block.querySelector('.r-item').value,
                    clause: block.querySelector('.r-clause').value,
                    particulars: block.querySelector('.r-particulars').value,
                    example: block.querySelector('.r-example').value
                });
            });

            if(payloads.length === 0) {
                alert("No rules to save!");
                return;
            }

            fetch('/save_rule', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ rules: payloads })
            }).then(() => {
                alert(`Successfully purged old tables and saved ${payloads.length} new record(s)!`);
                box.style.display = 'none';
                document.getElementById('rules-container').innerHTML = '';
                document.getElementById('log-btn').style.display = 'none';
            });
        }
    </script>
</body>
</html>
"""

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE)

@app.route('/upload_pdf', methods=['POST'])
def upload_pdf():
    if 'file' not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({"error": "No selected file"}), 400
    if file and file.filename.lower().endswith('.pdf'):
        file.save(WORKING_PDF_PATH)
        return jsonify({"status": "success"})
    return jsonify({"error": "File must be a PDF"}), 400

@app.route('/render_page/<int:page_num>')
def render_page(page_num):
    if not os.path.exists(WORKING_PDF_PATH):
        return "No PDF uploaded", 400
    doc = fitz.open(WORKING_PDF_PATH)
    page = doc[page_num - 1] 
    pix = page.get_pixmap(dpi=150)
    img_data = pix.tobytes("png")
    return send_file(io.BytesIO(img_data), mimetype='image/png')

@app.route('/search_pdf', methods=['POST'])
def search_pdf():
    data = request.json
    query = data.get('query', '').lower()
    if not query:
        return jsonify({"pages": []})
    
    if not os.path.exists(WORKING_PDF_PATH):
         return jsonify({"error": "No PDF loaded"}), 400
         
    try:
        doc = fitz.open(WORKING_PDF_PATH)
        found_pages = []
        for i in range(len(doc)):
            page = doc[i]
            text = page.get_text("text").lower()
            if query in text:
                found_pages.append(i + 1) 
                if len(found_pages) >= 15: 
                    break
        return jsonify({"pages": found_pages})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/extract_visual', methods=['POST'])
def extract_visual():
    data = request.json
    page_num = int(data['page'])
    section_name = data['section']
    
    if not os.path.exists(WORKING_PDF_PATH):
        return jsonify({"error": "No PDF loaded"}), 400
        
    doc = fitz.open(WORKING_PDF_PATH)
    page = doc[page_num - 1]
    pix = page.get_pixmap(dpi=150)
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    
    left = int(data['x'])
    top = int(data['y'])
    right = int(data['x'] + data['width'])
    bottom = int(data['y'] + data['height'])
    cropped_img = img.crop((left, top, right, bottom))
    
    prompt = f"""
    Extract the measurement rules from this visual snippet of the SMM 2008 for '{section_name}'. 
    
    CRITICAL INSTRUCTIONS:
    1. IGNORE FLUFF & NARRATIVE: Do not transcribe general explanations, context-building, or ranting. We ONLY want the vital, actionable data required to price or measure the item.
    2. TARGET MEASUREMENT PARTICULARS: Look exclusively for physical parameters, classifications, or metrics (e.g., "state depth", "state material", "classification of soil", "thickness of bed"). 
    3. BE RUTHLESSLY SUCCINCT: Strip away all filler words. Write "Depth of excavation" instead of "The depth of the excavation shall be stated in the description".
    4. SHRED COMMA-SEPARATED LISTS (CRITICAL): If a rule lists items together like "Kind, composition, mix of materials" or "Type, quality and size", you MUST split them into completely separate records. One record for "Kind of material", one for "Composition of material", and one for "Mix of materials". DO NOT combine them into a single particular.
    5. HANDLING EMPTY PARTICULARS (MANDATORY): If a block of text is purely narrative and lacks concrete measurement variables, do not litter the database with wording. Set the 'particulars' field exactly to: "No actionable measurement particulars". 
    6. The 'Item' name will be used to create an SQL database table, so keep it strictly to the core noun (e.g., "Excavation" not "Excavating trenches for foundations").
    7. Generate realistic examples for each particular. If you generate more than one example for a single record, delimit them using a semicolon (;).
    """
    
    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=[prompt, cropped_img],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=SMMSection,
                temperature=0.2 
            ),
        )
        
        if response.parsed:
            raw_rules = response.parsed.model_dump().get("rules", [])
            valid_rules = []
            
            for r in raw_rules:
                particulars_text = r.get("particulars", "").lower()
                if "no actionable measurement particulars" not in particulars_text:
                    valid_rules.append(r)
                    
            return jsonify({"rules": valid_rules}) 
        else:
            return jsonify({"error": "Failed to parse SMM structures from the image."})
            
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/save_rule', methods=['POST'])
def save_rule():
    data = request.json
    rules = data.get('rules', [])
    
    conn = sqlite3.connect('Table_descriptions_new.db')
    cursor = conn.cursor()
    
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
    existing_tables = cursor.fetchall()
    
    for table in existing_tables:
        cursor.execute(f'DROP TABLE IF EXISTS "{table[0]}"')
    
    for r in rules:
        raw_item_name = r.get('item', 'Unknown_Item')
        table_name = sanitize_table_name(raw_item_name)
        
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS "{table_name}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                section TEXT,
                clause TEXT,
                particulars TEXT,
                example TEXT
            )
        ''')
        
        cursor.execute(f'''
            INSERT INTO "{table_name}" (section, clause, particulars, example)
            VALUES (?, ?, ?, ?)
        ''', (r['section'], r['clause'], r['particulars'], r['example']))
        
    conn.commit()
    conn.close()
    return jsonify({"status": "success"})

if __name__ == '__main__':
    print("Starting AutoQS-pro Dynamic Table Extractor...")
    app.run(debug=True)