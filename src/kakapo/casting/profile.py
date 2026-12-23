"""The character-profile form the LLM fills in, shared by the voice cards and the casting."""
from kakapo import llm

AGES = ["儿童", "青年", "中年", "老年"]
PROFILE = llm.obj({"gender": {"type": "string", "enum": ["男", "女", "不明"]}, "age": {"type": "string", "enum": AGES + ["不明"]}, "identity": {"type": "string"},
                   "personality": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4}, "speech": {"type": "string"}})
# no one-sentence summary: casting and the cards use the fields above (brief()), so it was written for nothing
PROFILE_ASK = ("gender 性别；age 年龄段（儿童/青年/中年/老年）；identity 身份或职业；personality 性格（最多4个词）；"
               "speech 说话方式（如粗声大气、慢条斯理、文雅冷静）。证据不足的填“不明”。")


def brief(p):
    return f"{p.get('gender', '不明')}，{p.get('age', '不明')}，{p.get('identity', '')}；性格：{'、'.join(p.get('personality', []))}；说话：{p.get('speech', '')}"
