"""Number words in English, Hinglish and Hindi."""

DIGITS = {
    "0": "zero oh shunya shoonya sunya shuniya jeero शून्य शुन्य ज़ीरो ज़ीरो जीरो",
    "1": "one ek एक वन",
    "2": "two do दो टू",
    "3": "three teen tin तीन थ्री",
    "4": "four char chaar चार फोर फ़ोर",
    "5": "five paanch panch paach पांच पाँच पाच फाइव",
    "6": "six chhe che chhah chah chhai cheh chhey छह छः छ: छे छै सिक्स",
    "7": "seven saat sat सात सेवन",
    "8": "eight aath ath aat आठ एट",
    "9": "nine nau नौ नाइन",
}
TEENS = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
TENS = "twenty thirty forty fifty sixty seventy eighty ninety"
REPEATS = {"double": 2, "dabal": 2, "डबल": 2, "triple": 3, "tripal": 3, "ट्रिपल": 3}

ONE_DIGIT = {word: digit for digit, words in DIGITS.items() for word in words.split()}
TWO_DIGITS = {word: str(10 + i) for i, word in enumerate(TEENS.split())}
TENS_DIGIT = {word: str(2 + i) for i, word in enumerate(TENS.split())}
