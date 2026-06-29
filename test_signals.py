"""
Quick calibration harness — runs the four spec sample inputs through the pipeline
and prints each signal + the fused result. Run with: python test_signals.py
(No server needed. Works with or without a GROQ_API_KEY; without one the LLM signal
shows as None and the ensemble reweights to the two heuristics.)
"""

from dotenv import load_dotenv
load_dotenv()  # so the LLM signal sees GROQ_API_KEY when run standalone

import signals

SAMPLES = {
    "clearly AI": (
        "Artificial intelligence represents a transformative paradigm shift in modern "
        "society. It is important to note that while the benefits of AI are numerous, it "
        "is equally essential to consider the ethical implications. Furthermore, "
        "stakeholders across various sectors must collaborate to ensure responsible "
        "deployment."
    ),
    "clearly human": (
        "ok so i finally tried that new ramen place downtown and honestly? underwhelming. "
        "the broth was fine but they put WAY too much sodium in it and i was thirsty for "
        "like three hours after. my friend got the spicy version and said it was better. "
        "probably won't go back unless someone drags me there"
    ),
    "borderline: formal human": (
        "The relationship between monetary policy and asset price inflation has been "
        "extensively studied in the literature. Central banks face a fundamental tension "
        "between their mandate for price stability and the unintended consequences of "
        "prolonged low interest rates on equity and real estate valuations."
    ),
    "borderline: edited AI": (
        "I've been thinking a lot about remote work lately. There are genuine tradeoffs — "
        "flexibility and no commute on one side, isolation and blurred work-life "
        "boundaries on the other. Studies show productivity varies widely by individual "
        "and role type."
    ),
}

if __name__ == "__main__":
    for name, text in SAMPLES.items():
        r = signals.analyze(text)
        s = r["signals"]
        print(f"\n=== {name} ===")
        print(f"  llm={s['llm']}  stylometry={s['stylometry']}  markers={s['markers']}")
        print(f"  ai_likelihood={r['ai_likelihood']}  ->  "
              f"{r['attribution']} (confidence {r['confidence']})")
        print("  label:", r["label"].split(chr(10))[0])
