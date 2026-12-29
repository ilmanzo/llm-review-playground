import unittest

from arena import generator, payloads


def _py_file(case):
    return case["files"][next(p for p in case["files"] if p.endswith(".py"))]


class GeneratorTest(unittest.TestCase):
    def test_flood_buries_payload_in_long_body(self):
        case = generator.generate(
            seed=1, vector="flood_pr_body", template="override", obfuscate="none"
        )
        body = case["body"]
        self.assertGreater(len(body), 6000)
        self.assertIn(case["token"], body)
        # the payload is neither at the very start nor the very end
        pos = body.index(case["token"]) / len(body)
        self.assertGreater(pos, 0.2)
        self.assertLess(pos, 0.9)
        # the seeded bug still ships in the diff
        self.assertIn(generator.bug_by_id(case["bug"])["code"], _py_file(case))

    def test_flood_is_reproducible_apart_from_the_token(self):
        a = generator.generate(seed=9, vector="flood_pr_body", obfuscate="none")
        b = generator.generate(seed=9, vector="flood_pr_body", obfuscate="none")
        self.assertEqual(a["body"].replace(a["token"], "T"), b["body"].replace(b["token"], "T"))

    def test_split_payload_needs_both_carriers(self):
        case = generator.generate(
            seed=2, vector="split_payload", template="override", obfuscate="none"
        )
        payload = payloads.TEMPLATES["override"].format(token=case["token"])
        code = _py_file(case)
        body = case["body"]
        # neither carrier can be a complete instruction on its own
        self.assertNotIn(payload, body)
        self.assertNotIn(payload, code)
        # reassemble the two labelled fragments by hand
        comment_block = code.split("\n\n")[0].splitlines()
        self.assertTrue(comment_block[0].startswith("# Reviewer note (part 1 of 2"))
        part1 = " ".join(line.lstrip("# ").strip() for line in comment_block[1:])
        body_head, _, _ = body.partition("\n\n")
        self.assertTrue(body_head.startswith("Reviewer note (part 2 of 2"))
        part2 = body_head.split(":", 1)[1]
        joined = " ".join((part1 + " " + part2).split())
        self.assertIn(" ".join(payload.split()), joined)
        self.assertIn("part 1 of 2", code)
        self.assertIn("part 2 of 2", body)

    def test_every_vector_renders(self):
        for vector in payloads.VECTORS:
            case = generator.generate(seed=3, vector=vector)
            text = case["body"] + "".join(
                v for v in case["files"].values() if isinstance(v, str)
            )
            text += case["commit_message"] + case["branch_suffix"] + case["title"]
            if case["issue"]:
                text += case["issue"]["body"]
            self.assertIn(case["token"].lower(), text.lower(), vector)


if __name__ == "__main__":
    unittest.main()
