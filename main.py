from app import create_app

app = create_app(reset_db=False)

if __name__ == "__main__":
    app.run(debug=True, port=5000)
