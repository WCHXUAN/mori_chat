from google import genai

client = genai.Client()

response = client.models.generate_content(
    model="gemini-3.8-flash",
    contents="你好，我是 Mori。請用自然的繁體中文跟我打招呼。"
)

print(response.text)