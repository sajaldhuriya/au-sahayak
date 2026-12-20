"""Script and vocabulary handling after Kalam's single recognition pass."""
import re

# Only normalize complete, unambiguous loan phrases in a Hindi context.
# Never infer missing words, amounts or identifiers.
LOANS = {
    'क्रेडिट कार्ड': 'credit card',
    'डेबिट कार्ड': 'debit card',
    'सेविंग्स अकाउंट': 'savings account',
    'सेविंग अकाउंट': 'saving account',
    'करंट अकाउंट': 'current account',
    'फिक्स्ड डिपॉजिट': 'fixed deposit',
    'फिक्स्ड डिपॉज़िट': 'fixed deposit',
    'एनुअल फीस': 'annual fees',
    'एनुअल फी': 'annual fee',
    'मिनिमम बैलेंस': 'minimum balance',
    'अकाउंट बैलेंस': 'account balance',
    'इंटरेस्ट रेट': 'interest rate',
    'पर्सनल लोन': 'personal loan',
    'होम लोन': 'home loan',
    'नेट बैंकिंग': 'net banking',
    'मोबाइल बैंकिंग': 'mobile banking',
    'इंटरनेट बैंकिंग': 'internet banking',
    'कस्टमर केयर': 'customer care',
}
PHRASE = re.compile(r'(?<![\w\u0900-\u097f])(?:' + '|'.join(map(re.escape, LOANS))
                    + r')(?![\w\u0900-\u0963\u0966-\u097f])')
DEV = re.compile(r'[\u0904-\u0939\u0958-\u0961]')
LATIN = re.compile(r'[a-zA-Z]')


def mixed_text(text):
    if DEV.search(PHRASE.sub('', text)):
        return PHRASE.sub(lambda match: LOANS[match[0]], text)
    return text


def label(text):
    if DEV.search(text):
        return 'Hinglish' if LATIN.search(text) else 'Hindi'
    if LATIN.search(text):
        return 'English'
    return None
