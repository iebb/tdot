import Foundation
import NagramMessageHistory // MARK: NEXTGRAM
import NagramSettings // MARK: NEXTGRAM
import Postbox

/// The server's copy of a message the account already stores, keeping what the server's copy does not carry:
/// the outgoing live-location tag, the stored Incoming flag, a translation while the text and entities are
/// unchanged, a resolved fact check over a pending one with the same hash, and unlocked paid media.
/// (`SeedConfiguration.mergeMessageAttributes`, which Postbox applies to every update, keeps the rest.)
/// Used by edit updates and by feed pages, which refresh posts the account may already store.
func mergedServerMessageUpdate(previous previousMessage: Message, updated message: StoreMessage) -> StoreMessage {
    var updatedFlags = message.flags
    var updatedLocalTags = message.localTags
    var updatedAttributes = message.attributes
    if previousMessage.localTags.contains(.OutgoingLiveLocation) {
        updatedLocalTags.insert(.OutgoingLiveLocation)
    }
    if previousMessage.flags.contains(.Incoming) {
        updatedFlags.insert(.Incoming)
    } else {
        updatedFlags.remove(.Incoming)
    }

    if previousMessage.text == message.text {
        let previousEntities = previousMessage.textEntitiesAttribute?.entities ?? []
        let updatedEntities = (message.attributes.first(where: { $0 is TextEntitiesMessageAttribute }) as? TextEntitiesMessageAttribute)?.entities ?? []
        if previousEntities == updatedEntities, let translation = previousMessage.attributes.first(where: { $0 is TranslationMessageAttribute }) as? TranslationMessageAttribute {
            if message.attributes.firstIndex(where: { $0 is TranslationMessageAttribute }) == nil {
                updatedAttributes.append(translation)
            }
        }
    }

    if let previousFactCheckAttribute = previousMessage.attributes.first(where: { $0 is FactCheckMessageAttribute }) as? FactCheckMessageAttribute, let updatedFactCheckAttribute = message.attributes.first(where: { $0 is FactCheckMessageAttribute }) as? FactCheckMessageAttribute {
        if case .Pending = updatedFactCheckAttribute.content, updatedFactCheckAttribute.hash == previousFactCheckAttribute.hash {
            updatedAttributes.removeAll(where: { $0 is FactCheckMessageAttribute })
            updatedAttributes.append(previousFactCheckAttribute)
        }
    }

    var updatedMedia = message.media
    if let previousPaidContent = previousMessage.media.first(where: { $0 is TelegramMediaPaidContent }) as? TelegramMediaPaidContent, case .full = previousPaidContent.extendedMedia.first {
        updatedMedia = previousMessage.media
    }

    // MARK: NEXTGRAM — Carry local history across API edits and append the replaced text when enabled.
    if let retainedDeletion = previousMessage.attributes.first(where: { $0 is NagramDeletedMessageAttribute }) as? NagramDeletedMessageAttribute {
        updatedAttributes.removeAll(where: { $0 is NagramDeletedMessageAttribute })
        updatedAttributes.append(retainedDeletion)
    }
    let existingHistory = previousMessage.attributes.first(where: { $0 is NagramMessageHistoryAttribute }) as? NagramMessageHistoryAttribute
    updatedAttributes.removeAll(where: { $0 is NagramMessageHistoryAttribute })
    if NagramSettings.shared.saveMessageEditHistory && previousMessage.text != message.text {
        let editTimestamp = (message.attributes.first(where: { $0 is EditedMessageAttribute }) as? EditedMessageAttribute)?.date
            ?? Int32(clamping: Int64(Date().timeIntervalSince1970))
        updatedAttributes.append(NagramMessageHistoryAttribute(
            appending: NagramMessageEditVersion(text: previousMessage.text, timestamp: editTimestamp),
            to: existingHistory
        ))
    } else if let existingHistory {
        updatedAttributes.append(existingHistory)
    }


    return message.withUpdatedLocalTags(updatedLocalTags).withUpdatedFlags(updatedFlags).withUpdatedAttributes(updatedAttributes).withUpdatedMedia(updatedMedia)
}
