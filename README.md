# Finance Agent

## Installation Instructions

### Prerequisites
Before you start, ensure you have the following installed:
- Python 3.x or Node.js (for JavaScript)
- Docker (for containerized environment)

### Installation Steps

#### For Python Project:
1. Clone the repository:
   ```bash
   git clone https://github.com/irfan3838/Finance_Agent.git
   cd Finance_Agent
   ```
2. Set up a virtual environment:
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows use `venv\Scripts\activate`
   ```
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

#### For JavaScript Project:
1. Clone the repository (if you haven’t already):
   ```bash
   git clone https://github.com/irfan3838/Finance_Agent.git
   cd Finance_Agent
   ```
2. Install dependencies:
   ```bash
   npm install
   ```

### Running the Application

#### Running with Docker:
1. Build the Docker container:
   ```bash
   docker build -t finance-agent .
   ```
2. Run the Docker container:
   ```bash
   docker run -d -p 5000:5000 finance-agent
   ```

#### Running locally:
- For Python:
   ```bash
   python app.py
   ```

- For JavaScript:
   ```bash
   npm start
   ```

## Accessing the Application
After running the application, you can access it at `http://localhost:5000`.

## Author
- irfan3838