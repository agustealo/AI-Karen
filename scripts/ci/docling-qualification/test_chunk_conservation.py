"""Real SDK regression for the known nested-picture text omission."""
import unittest

from docling_core.types.doc import DoclingDocument, DocItemLabel
from docling_core.transforms.chunker.hierarchical_chunker import HierarchicalChunker
from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
from proof_chunk_conservation import PictureTraversingChunkProvider, fixture_tokenizer


class ChunkConservationTest(unittest.TestCase):
    def test_picture_text_conserved_in_both_chunkers(self):
        doc = DoclingDocument(name="chunk-picture-control")
        before = doc.add_text(label=DocItemLabel.TEXT, text="Before visual")
        picture = doc.add_picture()
        nested = doc.add_text(label=DocItemLabel.TEXT, text="Embedded source text", parent=picture)
        after = doc.add_text(label=DocItemLabel.TEXT, text="After visual")
        original = doc.model_dump(mode="json")
        baseline = list(HierarchicalChunker().chunk(dl_doc=doc))
        self.assertNotIn("Embedded source text", "\n".join(c.text for c in baseline))
        provider = PictureTraversingChunkProvider()
        tokenizer = fixture_tokenizer()
        for chunker in (HierarchicalChunker(serializer_provider=provider),
                        HybridChunker(serializer_provider=provider, tokenizer=tokenizer,
                                      merge_peers=False, repeat_table_header=False)):
            with self.subTest(chunker=type(chunker).__name__):
                chunks = list(chunker.chunk(dl_doc=doc))
                text = "\n".join(c.text for c in chunks)
                expected = ("Before visual", "Embedded source text", "After visual")
                self.assertEqual([text.count(v) for v in expected], [1, 1, 1])
                self.assertEqual([text.index(v) for v in expected], sorted(text.index(v) for v in expected))
                refs = [item.self_ref for c in chunks for item in c.meta.doc_items]
                self.assertCountEqual(refs, [before.self_ref, nested.self_ref, after.self_ref])
                self.assertTrue(all(not c.meta.headings for c in chunks))
                self.assertTrue(all(tokenizer.count_tokens(chunker.contextualize(c)) <= tokenizer.get_max_tokens()
                                    for c in chunks))
        self.assertEqual(doc.model_dump(mode="json"), original)


if __name__ == "__main__":
    unittest.main()
