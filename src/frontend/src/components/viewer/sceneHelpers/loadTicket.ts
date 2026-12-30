// One load's claim on the scene, and the one way a load is given up: its window ran out, a later replace took its
// place, or the user closed its model. Nothing can stop the work under way (a fetch, a parse), so whoever gives a
// load up doesn't wait for it, and the load asks `abandoned` before each thing it does to the scene.
// No three.js here.

export class ReplaceTimedOut extends Error {
    constructor(ms: number) {
        super(`the load did not finish within ${ms}ms; ending its window`);
        this.name = "ReplaceTimedOut";
    }
}

/** Not a failure: the model is not wanted any more. */
export class NotWanted extends Error {
    constructor(readonly why: "closed" | "replaced") {
        super(why === "closed" ? "the model was closed while it was loading" : "a later load has replaced the scene");
        this.name = "NotWanted";
    }
}

export class LoadTicket {
    private reason: Error | null = null;
    private end!: (why: Error) => void;
    private readonly ended = new Promise<never>((_, reject) => (this.end = reject));

    /** `windowMs`: how long the load may take from when it begins, instead of what is usual for it. `ofReplay`: it
     *  brings back a model that was on screen (loadedModelJournal.ts), so what it does to the open models is not the
     *  user's doing. */
    constructor(private readonly windowMs?: number, readonly ofReplay = false) {
        this.ended.catch(() => undefined);
    }

    get abandoned(): boolean {
        return this.reason !== null;
    }

    giveUp(why: Error): void {
        this.reason ??= why;
        this.end(this.reason);
    }

    /** `work`, or the reason as soon as the load is given up. */
    orGivenUp<T>(work: Promise<T>): Promise<T> {
        return Promise.race([this.ended, work]);
    }

    /** Begin the load, and with it its window. */
    async run<T>(load: () => Promise<T>, usualMs?: number): Promise<T> {
        if (this.reason) throw this.reason;
        const ms = this.windowMs ?? usualMs;
        const timer = ms === undefined ? undefined : setTimeout(() => this.giveUp(new ReplaceTimedOut(ms)), ms);
        try {
            return await this.orGivenUp(load());
        } finally {
            clearTimeout(timer);
        }
    }
}

let acting: LoadTicket | null = null;

/** Make a change to the scene or the open models for the load of `ticket`: whoever hears of it, at once, can ask
 *  `changedByReplay`. */
export function changeFor<T>(ticket: LoadTicket | undefined, change: () => T): T {
    const before = acting;
    acting = ticket ?? null;
    try {
        return change();
    } finally {
        acting = before;
    }
}

/** Whether the change being told of now is a replay's own. */
export const changedByReplay = (): boolean => acting?.ofReplay === true;
