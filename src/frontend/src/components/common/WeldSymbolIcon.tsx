// A weld type's ISO 2553 symbol, inline so it takes the text colour. The markup is the viewer's own
// (`weldSymbolSvg`, from a fixed table), never a string that came with a model or a result: this is the
// only component that inserts markup into the page (src/__tests__/markupInsertion.test.ts).

import React from "react";

import {weldSymbolSvg} from "@/utils/weldSymbols";

/** Nothing for a type with no symbol. */
const WeldSymbolIcon: React.FC<{type: string | null | undefined; size: number}> = ({type, size}) => {
    const svg = weldSymbolSvg(type, {size});
    return svg ? <span className="inline-flex shrink-0" aria-hidden="true" dangerouslySetInnerHTML={{__html: svg}} /> : null;
};

export default WeldSymbolIcon;
