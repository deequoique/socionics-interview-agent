"""PII redaction: each pattern, validator negatives, overlap order, idempotence."""

import unittest

from socionics_agent.guardrails.pii import luhn_valid, redact, valid_cn_id

VALID_ID = "11010519491231002X"
VALID_CARD = "4111111111111111"


class SeparatorTests(unittest.TestCase):
    def test_separated_and_fullwidth_digits(self):
        for raw in ("138 1234 5678", "138-1234-5678", "138.1234.5678", "１３８１２３４５６７８", "+86 138 1234 5678"):
            self.assertEqual(redact(f"电话{raw}。").text, "电话[手机号]。", raw)
        self.assertEqual(redact("call 9123-4567 now").text, "call [手机号] now")
        self.assertEqual(redact("4111 1111 1111 1111").text, "[银行卡号]")
        self.assertEqual(redact("4111.1111.1111.1111").text, "[银行卡号]")
        self.assertEqual(redact("４１１１１１１１１１１１１１１１").text, "[银行卡号]")
        self.assertEqual(redact("1101 0519 4912 3100 2X").text, "[身份证号]")
        self.assertEqual(redact("S 1234567 D").counts, {"nric": 1})

    def test_separated_non_pii_is_kept(self):
        for raw in ("1234 5678 9012 3456", "2024-11-27", "13.5 and 2.7"):
            self.assertEqual(redact(raw).counts, {}, raw)

    def test_legacy_does_not_tolerate_separators(self):
        self.assertEqual(redact("138-1234-5678", legacy=True).counts, {})


class RedactTests(unittest.TestCase):
    def check(self, raw, expected, kind):
        result = redact(raw)
        self.assertEqual(result.text, expected)
        self.assertEqual(result.counts, {kind: 1})

    def test_email(self):
        self.check("写信到 a.b+c@example.com 吧", "写信到 [邮箱] 吧", "email")

    def test_cn_mobile(self):
        self.check("我的电话13812345678。", "我的电话[手机号]。", "phone")
        self.check("+86 13812345678", "[手机号]", "phone")

    def test_sg_mobile(self):
        self.check("call 9123 4567 now", "call [手机号] now", "phone")
        self.check("+65 81234567", "[手机号]", "phone")

    def test_cn_id_checksum(self):
        self.assertTrue(valid_cn_id(VALID_ID))
        self.check(f"身份证{VALID_ID}", "身份证[身份证号]", "cn_id")
        self.assertFalse(valid_cn_id("110105194912310021"))
        self.assertEqual(redact("编号110105194912310021").counts.get("cn_id"), None)

    def test_bank_card_luhn(self):
        self.assertTrue(luhn_valid(VALID_CARD))
        self.check(f"卡号 {VALID_CARD}", "卡号 [银行卡号]", "bank_card")
        self.check("卡号 4111 1111 1111 1111", "卡号 [银行卡号]", "bank_card")
        # A non-Luhn digit run of card length is left alone.
        self.assertEqual(redact("订单 1234567890123456").text, "订单 1234567890123456")

    def test_nric(self):
        self.check("证件 S1234567D 。", "证件 [证件号] 。", "nric")
        self.check("f1234567x", "[证件号]", "nric")

    def test_benign_text_unchanged(self):
        for text in ("我花了 2023 年做这件事", "项目有 12345 行", "第 3 次尝试", "version 1.2.3"):
            self.assertEqual(redact(text), redact(text))
            self.assertEqual(redact(text).text, text)
            self.assertEqual(redact(text).counts, {})

    def test_mobile_inside_longer_digits_is_not_matched(self):
        self.assertEqual(redact("订单 138123456789012").counts.get("phone"), None)

    def test_idempotent_and_no_raw_value_in_counts(self):
        once = redact("13812345678 a@b.com")
        self.assertEqual(redact(once.text).text, once.text)
        self.assertEqual(redact(once.text).counts, {})
        self.assertNotIn("1381", str(once.counts))


if __name__ == "__main__":
    unittest.main()
