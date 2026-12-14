#!/usr/bin/perl
# 每个常驻进程只读取启动时选中的一个播放器，不接受运行时切换或控制指令。
use strict;
use warnings;
use FindBin;
use DynaLoader;

my ($bundle) = @ARGV;
die "无效的播放器" unless @ARGV == 1 &&
    ($bundle eq 'com.tencent.QQMusicMac' || $bundle eq 'com.netease.163music');

my $library = "$FindBin::Bin/../Frameworks/MediaRemoteAdapter.framework/MediaRemoteAdapter";
my $handle = DynaLoader::dl_load_file($library, 0) or die "MediaRemoteAdapter unavailable";
my $get = DynaLoader::dl_find_symbol($handle, 'adapter_get_env') or die "adapter_get_env unavailable";
DynaLoader::dl_install_xsub('main::read_session', $get);
$ENV{MEDIAREMOTEADAPTER_OPTION_bundle_id} = $bundle;
# 网易云暂停时有时只发布进度和进程信息。
$ENV{MEDIAREMOTEADAPTER_OPTION_allow_missing_title} = '' if $bundle eq 'com.netease.163music';
$ENV{MEDIAREMOTEADAPTER_OPTION_no_artwork} = '';
$ENV{MEDIAREMOTEADAPTER_OPTION_now} = '';

# 组件原本供单次查询使用。限制累计临时对象，空闲、超时或助手退出时释放进程。
for (1..256) {
    alarm 15;
    my $line = <STDIN>;
    last unless defined($line) && $line eq "get\n";
    alarm 4;
    read_session();
}
