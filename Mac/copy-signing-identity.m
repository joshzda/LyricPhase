#import <Foundation/Foundation.h>
#import <Security/Security.h>

// 只迁移与指定公开证书配对的身份。通过标准输入传入临时 PKCS#12 密码。
int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 4) return 1;
        NSData *der = [NSData dataWithContentsOfFile:@(argv[2])];
        if (!der) return 1;
        SecKeychainRef source = NULL;
        CFTypeRef identity = NULL;
        CFDataRef exported = NULL;
        OSStatus status = SecKeychainOpen(argv[1], &source);
        if (status) { fprintf(stderr, "打开登录钥匙串失败（%d）\n", (int)status); return 1; }
        NSDictionary *query = @{(__bridge id)kSecClass: (__bridge id)kSecClassIdentity,
                                (__bridge id)kSecAttrLabel: @"LyricPhase Local Signing",
                                (__bridge id)kSecMatchSearchList: @[(__bridge id)source],
                                (__bridge id)kSecReturnRef: @YES};
        status = SecItemCopyMatching((__bridge CFDictionaryRef)query, &identity);
        if (status) { fprintf(stderr, "查找项目签名身份失败（%d）\n", (int)status); return 1; }
        SecCertificateRef cert = NULL;
        if (SecIdentityCopyCertificate((SecIdentityRef)identity, &cert) ||
            ![der isEqualToData:CFBridgingRelease(SecCertificateCopyData(cert))]) return 1;
        NSData *secret = [[NSFileHandle fileHandleWithStandardInput] readDataToEndOfFile];
        NSString *password = [[NSString alloc] initWithData:secret encoding:NSUTF8StringEncoding];
        if (!password.length) return 1;
        SecItemImportExportKeyParameters params = {0};
        params.passphrase = (__bridge CFTypeRef)password;
        if (!status) status = SecItemExport(identity, kSecFormatPKCS12, 0, &params, &exported);
        if (status) {
            fprintf(stderr, "无法迁移 LyricPhase 签名身份（OSStatus %d）\n", (int)status);
            return 1;
        }
        return [CFBridgingRelease(exported) writeToFile:@(argv[3]) atomically:YES] ? 0 : 1;
    }
}
